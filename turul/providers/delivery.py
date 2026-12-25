"""Builds and releases: TeamCity, Azure Pipelines and Octopus Deploy.

A listing has the end of a log only for failures of one commit. ``item`` has the whole log of
one build or deployment. Logs are always sensitive.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import Field

from ..contracts import BearerCredential, Fact
from ..errors import NotFound, TurulError
from .sdk import (
    MAX_LOG,
    FactProvider,
    FactQuery,
    HttpOptions,
    clip,
    items,
    link,
    moment,
    need,
    party,
    pick,
    register,
    segment,
)
from .source import azure_devops_headers, azure_person

LATEST = 5


class TeamCityOptions(HttpOptions):
    build_types: list[str] = Field(min_length=1, max_length=20)
    logs: bool = True


def _numbered(reference: str, begins: str) -> str:
    """The number in a reference such as ``teamcity build 12``."""
    number = reference.removeprefix(begins)
    if number == reference or not number.isdecimal():
        raise NotFound("this cannot be opened")
    return number


def _log(http: Any, path: str, keep: int, params: dict[str, Any] | None = None) -> str:
    """The end of a log. A log that cannot be read does not hide what it belongs to."""
    try:
        text = http.tail(path, keep, params=params)
    except TurulError as error:
        return f"[log unavailable: {error.message}]"
    if len(text.encode()) < keep:
        return text
    return "[the beginning of this log is not shown]\n" + text.partition("\n")[2]


@register
class TeamCity(FactProvider):
    kind = "teamcity"
    family = "delivery"
    options_model = TeamCityOptions
    sensitive = True

    def check(self) -> None:
        for item in self.options.build_types:
            self.http.json(f"/app/rest/buildTypes/id:{segment(item)}", params={"fields": "id"})

    FIELDS = (
        "id,number,status,state,branchName,statusText,buildTypeId,startDate,finishDate,webUrl,"
        "revisions(revision(version)),triggered(user(username,name))"
    )

    def facts(self, query: FactQuery) -> list[Fact]:
        wanted = [f"revision:(version:{commit}),count:3" for commit in query.commits]
        found = []
        for build_type in self.options.build_types:
            for which in wanted or [f"count:{LATEST}"]:
                answer = self.http.json(
                    "/app/rest/builds",
                    params={
                        "locator": f"buildType:(id:{build_type}),"
                        f"branch:default:any,running:any,{which}",
                        "fields": f"build({self.FIELDS})",
                    },
                )
                keep = 20_000 if query.commits else 0
                found += [self._build(row, keep) for row in pick(answer, "build", default=[])]
        return found

    def item(self, reference: str) -> Fact:
        number = _numbered(reference, "teamcity build ")
        build = self.http.json(f"/app/rest/builds/id:{number}", params={"fields": self.FIELDS})
        if pick(build, "buildTypeId") not in self.options.build_types:
            raise NotFound("this build is not of a type that is configured here")
        return self._build(build, MAX_LOG, always=True)

    def _build(self, build: Any, keep: int, always: bool = False) -> Fact:
        """``keep`` is how much of the end of the log to read, if it failed or ``always``."""
        number = need(build, "id")
        running = pick(build, "state") != "finished"
        failed = not running and pick(build, "status") != "SUCCESS"
        parts = [str(pick(build, "statusText", default=""))]
        if failed:
            tests = self.http.json(
                "/app/rest/testOccurrences",
                params={
                    "locator": f"build:(id:{number}),status:FAILURE,count:100",
                    "fields": "testOccurrence(name)",
                },
            )
            names = [need(test, "name") for test in pick(tests, "testOccurrence", default=[])]
            parts += [f"failed: {name}" for name in names]
        if self.options.logs and keep and (failed or always):
            parts.append(_log(self.http, "/downloadBuildLog.html", keep, {"buildId": number}))
        who = pick(build, "triggered", "user")
        return self.fact(
            "build",
            f"Build {pick(build, 'number', default=number)} of {pick(build, 'buildTypeId')}",
            f"teamcity build {number}",
            attributes={
                "status": str(pick(build, "status", default="UNKNOWN")),
                "branch": str(pick(build, "branchName", default="")),
                "commit": str(pick(build, "revisions", "revision", 0, "version", default="")),
            },
            text="\n".join(part for part in parts if part) or None,
            at=moment(pick(build, "finishDate") or pick(build, "startDate")),
            url=link(pick(build, "webUrl")),
            people=party("started", pick(who, "name"), pick(who, "username")),
            signal="build_running" if running else "build_failed" if failed else "build_passed",
        )


class PipelinesOptions(HttpOptions):
    project: str = Field(pattern=r"^[^/\\?#]{1,100}$")
    definitions: list[int] = Field(min_length=1, max_length=20)
    logs: bool = True


@register
class AzurePipelines(FactProvider):
    kind = "azure-pipelines"
    family = "delivery"
    options_model = PipelinesOptions
    sensitive = True

    def _headers(self) -> dict[str, str]:
        return azure_devops_headers(self.env.credential, super()._headers())

    def _get(self, path: str, **params: Any) -> Any:
        return self.http.json(
            f"/{segment(self.options.project)}/_apis/build{path}",
            params={**params, "api-version": "7.1"},
        )

    def check(self) -> None:
        for definition in self.options.definitions:
            self._get(f"/definitions/{definition}")

    def facts(self, query: FactQuery) -> list[Fact]:
        answer = self._get(
            "/builds",
            definitions=",".join(map(str, self.options.definitions)),
            queryOrder="queueTimeDescending",
            **{"$top": 200},
        )
        builds = items(answer, "value")
        if query.commits:
            wanted = {*query.commits}
            builds = [build for build in builds if pick(build, "sourceVersion") in wanted]
        keep = 8000 if query.commits else 0
        return [self._build(build, keep) for build in builds[:10]]

    def item(self, reference: str) -> Fact:
        number = _numbered(reference, "azure pipelines build ")
        build = self._get(f"/builds/{number}")
        if pick(build, "definition", "id") not in self.options.definitions:
            raise NotFound("this build is not of a pipeline that is configured here")
        return self._build(build, MAX_LOG, always=True)

    def _build(self, build: Any, keep: int, always: bool = False) -> Fact:
        """``keep`` is how much of each log to read, if the step failed or ``always``."""
        number = need(build, "id")
        result = str(pick(build, "result", default=""))
        running = pick(build, "status") != "completed"
        failed = not running and result != "succeeded"
        parts: list[str] = []
        if failed or always:
            steps = [
                step
                for step in pick(self._get(f"/builds/{number}/timeline"), "records", default=[])
                if pick(step, "type") == "Task"
            ]
            # The failed steps first, because they are what people look for.
            steps.sort(key=lambda step: pick(step, "result") != "failed")
            for step in steps if always else steps[:3]:
                if pick(step, "result") != "failed" and not always:
                    continue
                parts.append(f"{pick(step, 'result', default='')}: {pick(step, 'name')}")
                log = pick(step, "log", "id")
                if log and self.options.logs and keep and sum(map(len, parts)) < MAX_LOG:
                    path = (
                        f"/{segment(self.options.project)}/_apis/build/builds/{number}/logs/{log}"
                    )
                    parts.append(_log(self.http, path, keep, {"api-version": "7.1"}).rstrip())
        return self.fact(
            "build",
            f"Build {pick(build, 'buildNumber', default=number)}"
            f" of {pick(build, 'definition', 'name', default='')}",
            f"azure pipelines build {number}",
            attributes={
                "status": result or "running",
                "branch": str(pick(build, "sourceBranch", default="")).removeprefix("refs/heads/"),
                "commit": str(pick(build, "sourceVersion", default="")),
            },
            text=clip("\n".join(parts), MAX_LOG) or None,
            at=moment(pick(build, "finishTime") or pick(build, "queueTime")),
            url=link(pick(build, "_links", "web", "href")),
            people=azure_person("started", pick(build, "requestedFor")),
            signal="build_running" if running else "build_failed" if failed else "build_passed",
        )


class OctopusOptions(HttpOptions):
    space: str = Field(pattern=r"^Spaces-\d+$")
    projects: list[str] = Field(min_length=1, max_length=20)
    logs: bool = True


@register
class Octopus(FactProvider):
    """The latest deployment of each project to each environment."""

    kind = "octopus"
    family = "delivery"
    options_model = OctopusOptions
    sensitive = True

    def _headers(self) -> dict[str, str]:
        credential = self.env.credential
        if isinstance(credential, BearerCredential):
            token = credential.token.get_secret_value()
            if token.startswith("API-"):
                return {"X-Octopus-ApiKey": token, "Accept": "application/json"}
        return super()._headers()

    def _get(self, path: str, **params: Any) -> Any:
        return self.http.json(f"/api/{self.options.space}{path}", params=params or None)

    def check(self) -> None:
        for project in self.options.projects:
            self._get(f"/projects/{segment(project)}")

    def _environments(self) -> dict[str, str]:
        return {
            need(item, "Id"): str(pick(item, "Name", default=""))
            for item in items(self._get("/environments/all"))
        }

    def facts(self, query: FactQuery) -> list[Fact]:
        names = self._environments()
        found = []
        for project in self.options.projects:
            head = self._get(f"/projects/{segment(project)}")
            answer = self._get("/deployments", projects=need(head, "Id"), take=50)
            seen = set()
            for deployment in items(answer, "Items"):
                environment = need(deployment, "EnvironmentId")
                if environment not in seen:
                    seen.add(environment)
                    title = str(pick(head, "Name", default=project))
                    where = names.get(environment, environment)
                    found.append(self._deployment(deployment, title, where, 20_000))
        return found

    def item(self, reference: str) -> Fact:
        if not re.fullmatch(r"Deployments-\d+", reference):
            raise NotFound("this cannot be opened")
        deployment = self._get(f"/deployments/{reference}")
        owner = need(deployment, "ProjectId")
        for project in self.options.projects:
            head = self._get(f"/projects/{segment(project)}")
            if need(head, "Id") == owner:
                environment = need(deployment, "EnvironmentId")
                where = self._environments().get(environment, environment)
                title = str(pick(head, "Name", default=project))
                return self._deployment(deployment, title, where, MAX_LOG, always=True)
        raise NotFound("this deployment is not of a project that is configured here")

    def _deployment(
        self, deployment: Any, project: str, environment: str, keep: int, always: bool = False
    ) -> Fact:
        task = self._get(f"/tasks/{segment(need(deployment, 'TaskId'))}")
        release = self._get(f"/releases/{segment(need(deployment, 'ReleaseId'))}")
        state = str(pick(task, "State", default="Unknown"))
        failed = state in ("Failed", "Canceled", "TimedOut")
        parts = []
        if always and (notes := str(pick(release, "ReleaseNotes", default="")).strip()):
            parts.append(f"Release notes:\n{notes}")
        if (failed or always) and self.options.logs:
            path = f"/api/{self.options.space}/tasks/{segment(need(task, 'Id'))}/raw"
            parts.append(_log(self.http, path, keep))
        version = str(pick(release, "Version", default=""))
        return self.fact(
            "deployment",
            f"{project} {version} to {environment}",
            need(deployment, "Id"),
            attributes={"state": state, "version": version, "environment": environment},
            text="\n\n".join(parts) or None,
            at=moment(pick(task, "CompletedTime") or pick(deployment, "Created")),
            people=party("started", pick(deployment, "DeployedBy")),
            signal="release_succeeded"
            if state == "Success"
            else "release_failed"
            if failed
            else "release_pending",
        )

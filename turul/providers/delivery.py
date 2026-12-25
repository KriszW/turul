"""Builds and releases: TeamCity, Azure Pipelines and Octopus Deploy.

Logs are fetched only for failures, only their tail, and are always sensitive.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from ..contracts import BearerCredential, Fact
from ..errors import TurulError
from .sdk import FactProvider, FactQuery, HttpOptions, items, need, pick, register, segment
from .source import azure_devops_headers


class TeamCityOptions(HttpOptions):
    build_types: list[str] = Field(min_length=1, max_length=20)
    failure_logs: bool = True


def _log(read: Any) -> str:
    try:
        return read()
    except TurulError as error:
        return f"[log unavailable: {error.message}]"


@register
class TeamCity(FactProvider):
    kind = "teamcity"
    family = "delivery"
    options_model = TeamCityOptions
    sensitive = True

    def check(self) -> None:
        for item in self.options.build_types:
            self.http.json(f"/app/rest/buildTypes/id:{segment(item)}", params={"fields": "id"})

    def facts(self, query: FactQuery) -> list[Fact]:
        found = []
        for build_type in self.options.build_types:
            for commit in query.commits:
                answer = self.http.json(
                    "/app/rest/builds",
                    params={
                        "locator": f"buildType:(id:{build_type}),revision:(version:{commit}),"
                        "branch:default:any,running:any,count:3",
                        "fields": "build(id,number,status,state,branchName,statusText)",
                    },
                )
                found += [self._build(build, commit) for build in pick(answer, "build", default=[])]
        return found

    def _build(self, build: Any, commit: str) -> Fact:
        number = need(build, "id")
        running = pick(build, "state") != "finished"
        failed = not running and pick(build, "status") != "SUCCESS"
        text = ""
        if failed:
            tests = self.http.json(
                "/app/rest/testOccurrences",
                params={
                    "locator": f"build:(id:{number}),status:FAILURE,count:20",
                    "fields": "testOccurrence(name)",
                },
            )
            names = [need(test, "name") for test in pick(tests, "testOccurrence", default=[])]
            text = "\n".join(f"failed: {name}" for name in names)
            if self.options.failure_logs:
                path = "/downloadBuildLog.html"
                text += "\n" + _log(lambda: self.http.tail(path, params={"buildId": number}))
        return self.fact(
            "build",
            f"Build {pick(build, 'number', default=number)}",
            f"teamcity build {number}",
            attributes={
                "status": str(pick(build, "status", default="UNKNOWN")),
                "branch": str(pick(build, "branchName", default="")),
                "commit": commit,
            },
            text=text or None,
            signal="build_running" if running else "build_failed" if failed else "build_passed",
        )


class PipelinesOptions(HttpOptions):
    project: str = Field(pattern=r"^[^/\\?#]{1,100}$")
    definitions: list[int] = Field(min_length=1, max_length=20)
    failure_logs: bool = True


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
        wanted = set(query.commits)
        builds = [b for b in items(answer, "value") if pick(b, "sourceVersion") in wanted]
        return [self._build(build) for build in builds[:10]]

    def _build(self, build: Any) -> Fact:
        number = need(build, "id")
        result = str(pick(build, "result", default=""))
        running = pick(build, "status") != "completed"
        failed = not running and result != "succeeded"
        text = ""
        if failed:
            timeline = self._get(f"/builds/{number}/timeline")
            broken = [
                record
                for record in pick(timeline, "records", default=[])
                if pick(record, "result") == "failed" and pick(record, "type") == "Task"
            ]
            for record in broken[:3]:
                text += f"failed: {pick(record, 'name', default='')}\n"
                log = pick(record, "log", "id")
                if log and self.options.failure_logs:
                    path = (
                        f"/{segment(self.options.project)}/_apis/build/builds/{number}/logs/{log}"
                    )
                    params = {"api-version": "7.1"}
                    text += _log(lambda p=path, q=params: self.http.tail(p, 8000, params=q)) + "\n"
        return self.fact(
            "build",
            f"Build {pick(build, 'buildNumber', default=number)}",
            f"azure pipelines build {number}",
            attributes={
                "status": result or "running",
                "pipeline": str(pick(build, "definition", "name", default="")),
                "commit": str(pick(build, "sourceVersion", default="")),
            },
            text=text or None,
            signal="build_running" if running else "build_failed" if failed else "build_passed",
        )


class OctopusOptions(HttpOptions):
    space: str = Field(pattern=r"^Spaces-\d+$")
    projects: list[str] = Field(min_length=1, max_length=20)
    failure_logs: bool = True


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

    def facts(self, query: FactQuery) -> list[Fact]:
        names = {
            need(item, "Id"): str(pick(item, "Name", default=""))
            for item in items(self._get("/environments/all"))
        }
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
                    found.append(self._deployment(deployment, title, where))
        return found

    def _deployment(self, deployment: Any, project: str, environment: str) -> Fact:
        task = self._get(f"/tasks/{segment(need(deployment, 'TaskId'))}")
        release = self._get(f"/releases/{segment(need(deployment, 'ReleaseId'))}")
        state = str(pick(task, "State", default="Unknown"))
        failed = state in ("Failed", "Canceled", "TimedOut")
        text = None
        if failed and self.options.failure_logs:
            path = f"/api/{self.options.space}/tasks/{segment(need(task, 'Id'))}/raw"
            text = _log(lambda: self.http.tail(path))
        version = str(pick(release, "Version", default=""))
        return self.fact(
            "deployment",
            f"{project} {version} to {environment}",
            need(deployment, "Id"),
            attributes={"state": state, "version": version, "environment": environment},
            text=text,
            signal="release_succeeded"
            if state == "Success"
            else "release_failed"
            if failed
            else "release_pending",
        )

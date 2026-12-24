"""Sensitive operational observations; never return upstream text or log lines."""

import json
import math
import re
from datetime import UTC, datetime
from io import BytesIO
from typing import Annotated, Literal

from pydantic import Field, NonNegativeInt, PositiveInt, TypeAdapter

from .sdk import Facts, Options, ProviderError, Reader, register, segment


class History(Options):
    limit: int = Field(default=5, ge=1, le=10)


class TeamCity(History):
    build_type: str = Field(pattern=r"^[A-Za-z0-9_]{1,225}$")
    include_logs: bool = False


class AzurePipelines(History):
    project: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_. -]{0,63}$")
    definition_id: PositiveInt
    include_logs: bool = False


class Octopus(History):
    space_id: str = Field(pattern=r"^Spaces-[0-9]+$")
    project_id: str = Field(pattern=r"^Projects-[0-9]+$")
    environment_id: str = Field(pattern=r"^Environments-[0-9]+$")


_ID = TypeAdapter(PositiveInt)
_COUNT = TypeAdapter(NonNegativeInt)
_REVISION = re.compile(r"(?:[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?|[0-9]{1,20})")
_ERROR = re.compile(rb"\berrors?\b", re.IGNORECASE)
_WARNING = re.compile(rb"\bwarnings?\b", re.IGNORECASE)
_VERSION = {"api-version": "7.1"}


def _utc(value: str) -> str:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ProviderError("Missing observation timezone")
    try:
        return stamp.astimezone(UTC).isoformat()
    except OverflowError:
        raise ProviderError("Invalid observation time") from None


def _records(items: list, limit: int, key: str = "id") -> list:
    if not isinstance(items, list) or len(items) > limit:
        raise ProviderError("Unexpected provider selection")
    ids = [item[key] for item in items]
    if key == "id":
        for value in ids:
            _ID.validate_python(value, strict=True)
    if len(set(ids)) != len(ids):
        raise ProviderError("Duplicate provider record")
    return items


def _build(provider, scope, item, status, finished, revisions):
    return {
        "kind": "build",
        "provider": provider,
        "scope": scope,
        "id": item["id"],
        "status": status,
        "finished_at": _utc(finished),
        "revisions": [v for v in revisions if _REVISION.fullmatch(v)],
    }


def _count_log(fact: dict, data: bytes):
    counts = fact.setdefault("log", {"lines": 0, "error_lines": 0, "warning_lines": 0})
    for line in BytesIO(data):
        counts["lines"] += 1
        counts["error_lines"] += bool(_ERROR.search(line))
        counts["warning_lines"] += bool(_WARNING.search(line))


@register("teamcity", TeamCity)
async def teamcity(reader: Reader, options: TeamCity, revision: str | None):
    locator = f"buildType:(id:{options.build_type}),state:finished,count:{options.limit}"
    fields = (
        "build(id,buildTypeId,status,canceledInfo,finishDate,revisions(revision(version)),"
        "testOccurrences(count,passed,failed,ignored))"
    )
    data = await reader.json(
        "/app/rest/builds",
        params={"locator": locator, "fields": fields},
        headers={"Accept": "application/json"},
    )
    facts = []
    for item in _records(data["build"], options.limit):
        if item["buildTypeId"] != options.build_type:
            raise ProviderError("Unexpected build type")
        status = {"SUCCESS": "succeeded", "FAILURE": "failed", "ERROR": "failed"}.get(
            item.get("status"), "unknown"
        )
        fact = _build(
            "teamcity",
            {"build_type": options.build_type},
            item,
            "canceled" if item.get("canceledInfo") is not None else status,
            item["finishDate"],
            [r["version"] for r in item.get("revisions", {}).get("revision", [])],
        )
        tests = item.get("testOccurrences")
        if tests is not None:
            fact["tests"] = {
                key: _COUNT.validate_python(tests[key], strict=True)
                for key in ("count", "passed", "failed", "ignored")
                if key in tests
            }
        if options.include_logs:
            log = await reader.read("/downloadBuildLog.html", params={"buildId": item["id"]})
            _count_log(fact, log)
        facts.append(fact)
    return Facts(facts=facts)


@register("azure-pipelines", AzurePipelines)
async def azure_pipelines(reader: Reader, options: AzurePipelines, revision: str | None):
    path = f"/{segment(options.project)}/_apis/build/builds"
    data = await reader.json(
        path,
        params={
            **_VERSION,
            "definitions": options.definition_id,
            "statusFilter": "completed",
            "queryOrder": "finishTimeDescending",
            "$top": options.limit,
        },
    )
    facts = []
    for item in _records(data["value"], options.limit):
        project = item["project"]
        definition = _ID.validate_python(item["definition"]["id"], strict=True)
        if definition != options.definition_id or options.project not in (
            project.get("id"),
            project.get("name"),
        ):
            raise ProviderError("Unexpected pipeline scope")
        status = {
            "succeeded": "succeeded",
            "partiallySucceeded": "partial",
            "failed": "failed",
            "canceled": "canceled",
        }.get(item.get("result"), "unknown")
        fact = _build(
            "azure-pipelines",
            {"project": options.project, "definition_id": definition},
            item,
            status,
            item["finishTime"],
            [item.get("sourceVersion", "")],
        )
        if options.include_logs:
            base = f"{path}/{item['id']}/logs"
            logs = await reader.json(base, params=_VERSION, headers={"Accept": "application/json"})
            for log in _records(logs["value"], 32):
                content = await reader.read(
                    f"{base}/{log['id']}", params=_VERSION, headers={"Accept": "text/plain"}
                )
                _count_log(fact, content)
        facts.append(fact)
    return Facts(facts=facts)


@register("octopus", Octopus)
async def octopus(reader: Reader, options: Octopus, revision: str | None):
    auth = {"X-Octopus-ApiKey": reader.token}
    path = f"/api/{options.space_id}"
    data = await reader.json(
        path + "/deployments",
        params={
            "projects": options.project_id,
            "environments": options.environment_id,
            "take": options.limit,
        },
        auth=auth,
    )
    facts = []
    for item in _records(data["Items"], options.limit, "Id"):
        if (
            item["SpaceId"] != options.space_id
            or item["ProjectId"] != options.project_id
            or item["EnvironmentId"] != options.environment_id
            or not re.fullmatch(r"Deployments-[0-9]+", item["Id"])
            or not re.fullmatch(r"Releases-[0-9]+", item["ReleaseId"])
            or not re.fullmatch(r"ServerTasks-[0-9]+", item["TaskId"])
        ):
            raise ProviderError("Unexpected deployment scope")
        task = await reader.json(f"{path}/tasks/{item['TaskId']}", auth=auth)
        if task["Id"] != item["TaskId"] or task["SpaceId"] != options.space_id:
            raise ProviderError("Unexpected deployment task")
        status = {
            "Success": "succeeded",
            "Failed": "failed",
            "Canceled": "canceled",
            "Executing": "running",
            "Queued": "queued",
            "TimedOut": "timed_out",
        }.get(task["State"], "unknown")
        facts.append(
            {
                "kind": "deployment",
                "provider": "octopus",
                "scope": options.model_dump(exclude={"limit"}),
                "id": item["Id"],
                "release_id": item["ReleaseId"],
                "created_at": _utc(item["Created"]),
                "status": status,
            }
        )
    return Facts(facts=facts)


_Identifier = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]
_Selector = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:/-]{1,128}$")]


class AzureDataExplorer(Options):
    database: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$")
    table: _Identifier
    service: _Selector
    service_column: _Identifier = "Service"
    time_column: _Identifier = "TimeGenerated"
    window_minutes: int = Field(default=15, ge=1, le=1440)


class Prometheus(Options):
    metric: str = Field(pattern=r"^[a-zA-Z_:][a-zA-Z0-9_:]{0,127}$")
    job: _Selector
    aggregation: Literal["sum", "avg", "min", "max", "count"] = "sum"


def _metric(provider: str, scope: dict, aggregation: str, value: float, observed_at: str):
    return Facts(
        facts=[
            {
                "kind": "metric",
                "provider": provider,
                "scope": scope,
                "aggregation": aggregation,
                "value": value,
                "observed_at": observed_at,
            }
        ]
    )


@register("adx", AzureDataExplorer)
async def adx(reader: Reader, options: AzureDataExplorer, revision: str | None):
    query = (
        f"table('{options.table}')"
        f" | where ['{options.time_column}'] between (ago({options.window_minutes}m) .. now())"
        f" | where ['{options.service_column}'] == '{options.service}'"
        " | summarize Value=count() | extend ObservedAt=now()"
    )
    frames = await reader.json(
        "/v2/rest/query",
        headers={"Content-Type": "application/json"},
        query_body=json.dumps({"db": options.database, "csl": query}).encode(),
    )
    # Kusto can report a partial query failure after returning rows with HTTP 200.
    completion = frames[-1]
    if (
        frames[0]["FrameType"] != "DataSetHeader"
        or frames[0].get("IsProgressive")
        or completion["FrameType"] != "DataSetCompletion"
        or completion["HasErrors"] is not False
        or completion["Cancelled"] is not False
        or completion.get("OneApiErrors")
    ):
        raise ProviderError("Incomplete telemetry query")
    (table,) = [f for f in frames if f.get("TableKind") == "PrimaryResult"]
    if table["FrameType"] != "DataTable" or [c["ColumnName"] for c in table["Columns"]] != [
        "Value",
        "ObservedAt",
    ]:
        raise ProviderError("Unexpected telemetry columns")
    ((count, stamp),) = table["Rows"]
    value = _COUNT.validate_python(count, strict=True)
    return _metric("adx", options.model_dump(), "count", value, _utc(stamp))


@register("prometheus", Prometheus)
async def prometheus(reader: Reader, options: Prometheus, revision: str | None):
    query = f'{options.aggregation}({{__name__="{options.metric}",job="{options.job}"}})'
    response = await reader.json("/api/v1/query", params={"query": query, "timeout": "5s"})
    if response["status"] != "success" or response.get("warnings"):
        raise ProviderError("Incomplete telemetry query")
    data = response["data"]
    samples = data["result"]
    if data["resultType"] != "vector" or not isinstance(samples, list):
        raise ProviderError("Unexpected telemetry result")
    if not samples:
        return Facts(facts=[])
    (sample,) = samples
    if sample["metric"] != {} or not isinstance(sample["value"], list):
        raise ProviderError("Unexpected telemetry sample")
    timestamp, raw = sample["value"]
    if type(timestamp) not in (int, float) or not isinstance(raw, str):
        raise ProviderError("Invalid telemetry sample")
    value = float(raw)
    if not math.isfinite(value) or timestamp < 0:
        raise ProviderError("Invalid telemetry value or timestamp")
    try:
        stamp = datetime.fromtimestamp(timestamp, UTC).isoformat()
    except (OverflowError, OSError):
        raise ProviderError("Invalid telemetry timestamp") from None
    scope = options.model_dump(exclude={"aggregation"})
    return _metric("prometheus", scope, options.aggregation, value, stamp)

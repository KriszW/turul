"""Clusters and telemetry: Kubernetes, Helm, Azure Data Explorer and Prometheus."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from .company import CANARIES
from .core import Request, Response, Simulator, Stop, reply, route, text

# When the order service began to time out, in days before now: right after the deployment of
# 1.2.0, whose migration still holds a lock.
TROUBLE = 0.249
Row = dict[str, Any]

# --- Kubernetes and Helm --------------------------------------------------------------

NAMESPACE = "/kubernetes/{}/namespaces/shop"


@route("GET", NAMESPACE.format("apis/apps/v1") + r"/(\w+)", "kubernetes")
def workloads(sim: Simulator, request: Request, kind: str) -> Response:
    if kind != "deployments":
        return reply({"items": [], "metadata": {}})
    env = [{"name": name, "value": CANARIES["secret"]} for name in sim.live.get("env", ["DB_URL"])]
    settings: list[Row] = [{"configMapRef": {"name": "orders-settings"}}]
    if sim.live.get("secret_env"):
        settings.append({"secretRef": {"name": "orders-secrets"}})
    container = {
        "name": "api",
        "image": "registry.example/orders@sha256:" + "a" * 64,
        "env": env,
        "envFrom": settings,
    }
    item = {
        "metadata": {"name": "orders-api", "generation": 3},
        "spec": {
            "replicas": 2,
            "selector": sim.live.get("selector", {"matchLabels": {"app": "orders"}}),
            "template": {
                "metadata": {"labels": {"app": "orders"}},
                "spec": {"containers": [container]},
            },
        },
        "status": {
            "replicas": 2,
            "readyReplicas": sim.live.get("ready", 2),
            "observedGeneration": 3,
        },
    }
    return reply({"items": [item], "metadata": {}})


@route("GET", NAMESPACE.format("api/v1") + "/services", "kubernetes")
def services(sim: Simulator, request: Request) -> Response:
    rows = [
        {"metadata": {"name": "orders"}, "spec": {"selector": {"app": "orders"}}},
        {"metadata": {"name": "other"}, "spec": {"selector": {"app": "other"}}},
        {"metadata": {"name": "external"}, "spec": {}},
    ]
    return reply({"items": rows, "metadata": {}})


@route("GET", NAMESPACE.format("api/v1") + "/configmaps/orders-settings", "kubernetes")
def config_map(sim: Simulator, request: Request) -> Response:
    return reply({"data": {"LOG_LEVEL": "debug", "OWNER": CANARIES["email"]}})


def _selected(selector: str, app: str) -> bool:
    """Whether a selector takes pods of an app. Only selectors by that label are known."""
    if found := re.fullmatch(r"app=(\w+)", selector):
        return app == found[1]
    if found := re.fullmatch(r"app (in|notin) \((\w+(?:,\w+)*)\)", selector):
        return (app in found[2].split(",")) == (found[1] == "in")
    raise Stop(400)


@route("GET", NAMESPACE.format("api/v1") + "/pods", "kubernetes")
def pods(sim: Simulator, request: Request) -> Response:
    selector = request.one("labelSelector")
    rows: list[Row] = [
        {
            "metadata": {
                "name": pod["name"],
                "creationTimestamp": f"{sim.at(pod['ago']):%Y-%m-%dT%H:%M:%SZ}",
            },
            "status": {
                "containerStatuses": [
                    {
                        "name": pod["container"],
                        "restartCount": int("before" in pod),
                        "state": {"running": {}},
                    }
                ]
            },
        }
        for pod in sim.company["pods"]
        if _selected(selector, pod["app"])
    ]
    if sim.live.get("starting_pod"):
        waiting = {"name": "api", "restartCount": 0, "state": {"waiting": {"reason": "Pulling"}}}
        rows.append(
            {
                "metadata": {"name": "orders-api-new"},
                "status": {"containerStatuses": [waiting]},
            }
        )
    # One pod at a time, so that every reader has to follow the pages.
    at = int(request.one("continue", "0"))
    more = {"continue": str(at + 1)} if at + 1 < len(rows) else {}
    return reply({"items": rows[at : at + 1], "metadata": more})


@route("GET", NAMESPACE.format("api/v1") + r"/pods/([^/]+)/log", "kubernetes")
def pod_log(sim: Simulator, request: Request, name: str) -> Response:
    pod = next((pod for pod in sim.company["pods"] if pod["name"] == name), None)
    if pod is None:
        raise Stop(404)
    previous = request.one("previous") == "true"
    if request.one("container") != pod["container"] or request.one("timestamps") != "true":
        raise Stop(400)
    if previous and ("before" not in pod or sim.live.get("lost_log")):
        raise Stop(400)
    since = datetime.fromisoformat(request.one("sinceTime"))
    lines = [
        f"{sim.at(ago):%Y-%m-%dT%H:%M:%S.123456789Z} {line}\n"
        for ago, line in (pod["before"] if previous else pod["lines"])
        if sim.at(ago) >= since
    ]
    return text("".join(lines[-int(request.one("tailLines")) :]))


@route("GET", NAMESPACE.format("api/v1") + "/events", "kubernetes")
def events(sim: Simulator, request: Request) -> Response:
    rows = [
        {
            "lastTimestamp": f"{sim.at(ago):%Y-%m-%dT%H:%M:%SZ}",
            "type": kind,
            "reason": reason,
            "involvedObject": {"kind": what, "name": name},
            "count": count,
            "message": message,
        }
        for ago, kind, reason, what, name, count, message in sim.company["events"]
    ]
    return reply({"items": rows, "metadata": {}})


@route("GET", NAMESPACE.format("api/v1") + "/secrets", "kubernetes")
def secrets(sim: Simulator, request: Request) -> Response:
    if request.one("labelSelector") != "owner=helm":
        raise Stop(403)
    rows: list[Row] = []
    for version, status in ((1, "superseded"), (2, "deployed")):
        labels = {"name": "orders", "version": str(version), "status": status, "owner": "helm"}
        rows.append({"metadata": {"labels": labels}})
    if "PartialObjectMetadataList" not in request.headers["accept"] or sim.live.get("full_secrets"):
        rows = [row | {"data": {"release": CANARIES["secret"]}} for row in rows]
    return reply({"items": rows, "metadata": {}})


# --- Azure Data Explorer ------------------------------------------------------------------

REQUESTS = {
    "Timestamp": "datetime",
    "Operation": "string",
    "Status": "int",
    "DurationMs": "real",
    "Caller": "string",
    "ClientIp": "string",
    "Message": "string",
    "Details": "dynamic",
}
OPERATIONS = ("POST /orders", "GET /orders/{id}", "POST /orders/{id}/cancel")


def _requests(sim: Simulator) -> list[Row]:
    """Two days of requests to the order service, one every ten minutes."""
    rows = []
    for step in range(288):
        at, what = sim.at(step / 144), OPERATIONS[step % 3]
        row = {
            "Timestamp": at,
            "Operation": what,
            "Status": 200,
            "DurationMs": 40.0 + step % 7,
            "Caller": CANARIES["email"] if step % 5 == 0 else "staff",
            "ClientIp": CANARIES["ip"],
            "Message": "ok",
            "Details": {"order": f"{36000 + step:x}"},
        }
        if what == OPERATIONS[0] and at >= sim.at(TROUBLE):
            late = "Timeout while writing order_totals"
            row |= {"Status": 500, "DurationMs": 30000.0, "Message": late}
        elif what == OPERATIONS[2] and step % 9 == 2:
            row |= {"Status": 401, "Message": "Only staff may cancel an order"}
        rows.append(row)
    return rows


NAME = r"\['([^'\]]+)'\]"
TEXT = rf"(?:tostring\({NAME}\)|{NAME})"


def _known(name: str) -> str:
    if name not in REQUESTS:
        raise Stop(400)
    return name


def _condition(line: str, values: dict[str, str]) -> Callable[[Row], bool]:
    """One condition in the grammar that Turul writes. Everything else is refused."""
    if found := re.fullmatch(rf"{NAME} between \(datetime\((\S+)\) \.\. datetime\((\S+)\)\)", line):
        column = _known(found[1])
        first, last = datetime.fromisoformat(found[2]), datetime.fromisoformat(found[3])
        return lambda row: first <= row[column] <= last
    if found := re.fullmatch(rf"(?:todouble\({NAME}\)|{NAME}) ([<>]) (\S+)", line):
        limit: Any
        if found[1]:
            column, limit = _known(found[1]), float(found[4])
        else:
            column = _known(found[2])
            limit = datetime.fromisoformat(found[4].removeprefix("datetime(").removesuffix(")"))
        over = found[3] == ">"
        return lambda row: row[column] > limit if over else row[column] < limit
    tests = []
    for part in line.split(" or "):
        found = re.fullmatch(rf"{TEXT} (=~|!~|contains) (p\d+)", part)
        if not found or found[4] not in values:
            raise Stop(400)
        column = _known(found[1] or found[2])
        # Text operators need text, so every other column has to be converted.
        if bool(found[2]) != (REQUESTS[column] == "string"):
            raise Stop(400)
        tests.append((column, found[3], values[found[4]].casefold()))

    def fits(row: Row) -> bool:
        for column, sign, value in tests:
            cell = row[column]
            mine = (cell if isinstance(cell, str) else json.dumps(cell, default=_json)).casefold()
            if {"=~": mine == value, "!~": mine != value, "contains": value in mine}[sign]:
                return True
        return False

    return fits


def _counted(rows: list[Row], keys: str) -> list[Row]:
    names = []
    for part in re.split(r", (?=\[)", keys):
        if found := re.fullmatch(rf"\['time'\] = bin\({NAME}, (\d+)s\)", part):
            size = int(found[2])
            for row in rows:
                at = row[_known(found[1])]
                row["time"] = datetime.fromtimestamp(at.timestamp() // size * size, at.tzinfo)
            names.append("time")
        elif found := re.fullmatch(NAME, part):
            names.append(_known(found[1]))
        else:
            raise Stop(400)
    counts = Counter(tuple(row[name] for name in names) for row in rows)
    return [dict(zip(names, key, strict=True)) | {"count": n} for key, n in counts.items()]


def _kusto(sim: Simulator, query: str, values: dict[str, str]) -> tuple[list[str], list[list[Any]]]:
    lines = query.split("\n")
    if values:
        named = ", ".join(f"{name}:string" for name in values)
        if lines.pop(0) != f"declare query_parameters({named});":
            raise Stop(400)
    if lines[0] == "['Requests'] | getschema | project ColumnName, ColumnType":
        return ["ColumnName", "ColumnType"], [[name, kind] for name, kind in REQUESTS.items()]
    if lines.pop(0) != "['Requests']":
        raise Stop(400)
    rows, columns = _requests(sim), [*REQUESTS]
    for line in lines:
        if line.startswith("| where "):
            fits = _condition(line.removeprefix("| where "), values)
            rows = [row for row in rows if fits(row)]
        elif line.startswith("| summarize ['count'] = count() by "):
            rows = _counted(rows, line.partition(" by ")[2])
        elif found := re.fullmatch(rf"\| top (\d+) by {NAME} desc", line):
            rows = sorted(rows, key=lambda row: row[found[2]], reverse=True)[: int(found[1])]
        elif line == "| order by ['time'] asc":
            rows.sort(key=lambda row: row["time"])
        elif line.startswith("| project "):
            columns = re.findall(NAME, line)
        else:
            raise Stop(400)
    return columns, [[row[name] for name in columns] for row in rows]


@route("POST", r"/adx/v1/rest/query", "adx")
def adx(sim: Simulator, request: Request) -> Response:
    asked = request.json()
    options = asked["properties"]["Options"]
    if not options["request_readonly_hardline"]:
        raise Stop(400)
    rows: list[Any]
    if asked["csl"].startswith(("[", "declare ")):
        columns, rows = _kusto(sim, asked["csl"], asked["properties"]["Parameters"])
        rows = json.loads(json.dumps(rows[: options["query_take_max_records"]], default=_json))
    else:
        columns = ["operation", "caller"]
        rows = [["POST orders/{id}/cancel", CANARIES["email"]]]
    if sim.live.get("adx_partial"):
        rows.append({"Exceptions": ["partial"]})
    return reply({"Tables": [{"Columns": [{"ColumnName": c} for c in columns], "Rows": rows}]})


def _json(value: Any) -> str:
    return f"{value:%Y-%m-%dT%H:%M:%SZ}"


# --- Prometheus ----------------------------------------------------------------------------

SERIES: dict[str, list[dict[str, str]]] = {
    "http_requests_total": [
        {"route": "/orders", "status": "200", "client": CANARIES["ip"]},
        {"route": "/orders", "status": "500", "client": CANARIES["ip"]},
        {"route": "/orders/{id}", "status": "200", "client": "198.51.100.4"},
    ],
    "db_connections_in_use": [{"database": "orders"}, {"database": "ledger"}],
}
_QUOTED = r'"((?:[^"\\]|\\.)*)"'
MATCHER = re.compile(rf"(\w+)(=~|!=|=){_QUOTED}")
_ONE = MATCHER.pattern.replace("(\\w", "(?:\\w").replace("(=~", "(?:=~").replace('"((', '"(?:(')
PROMQL = re.compile(
    r"(?:(?P<how>sum|avg) by \((?P<by>\w+(?:, \w+)*)\) \()?(?P<rate>rate\()?"
    rf"(?P<metric>\w+)\{{(?P<matchers>(?:{_ONE}(?:,{_ONE})*)?)\}}"
    r"(?(rate)\[\d+s\]\))(?(how)\))"
)


def _value(metric: str, labels: dict[str, str], trouble: bool) -> float:
    """Errors a second and used connections, which both go up when the trouble begins."""
    if metric == "db_connections_in_use":
        return 100.0 if trouble and labels["database"] == "orders" else 12.0
    if labels["status"] == "500":
        return 0.8 if trouble else 0.0
    return 0.2 if trouble and labels["route"] == "/orders" else 1.0


def _chosen(labels: dict[str, str], matchers: str) -> bool:
    for name, sign, quoted in MATCHER.findall(matchers):
        wanted = re.sub(r"\\(.)", lambda found: "\n" if found[1] == "n" else found[1], quoted)
        mine = labels.get(name, "")
        if sign == "=~":
            if not re.fullmatch(wanted, mine):
                return False
        elif (mine == wanted) != (sign == "="):
            return False
    return True


def _matrix(series: list[Row]) -> Response:
    return reply({"status": "success", "data": {"resultType": "matrix", "result": series}})


@route("GET", r"/prometheus/api/v1/labels", "prometheus")
def prometheus_labels(sim: Simulator, request: Request) -> Response:
    names = {name for labels in SERIES.get(request.one("match[]"), []) for name in labels}
    return reply({"status": "success", "data": sorted(names | {"__name__"} if names else names)})


@route("GET", r"/prometheus/api/v1/query", "prometheus")
def prometheus(sim: Simulator, request: Request) -> Response:
    now = sim.clock()
    series = [
        {"metric": {"route": "/orders", "client": CANARIES["ip"]}, "value": [now, "0.42"]},
        {"metric": {"route": "/orders/{id}"}, "value": [now, "NaN"]},
    ]
    return reply({"status": "success", "data": {"resultType": "vector", "result": series}})


@route("GET", r"/prometheus/api/v1/query_range", "prometheus")
def prometheus_range(sim: Simulator, request: Request) -> Response:
    first, last = (datetime.fromisoformat(request.one(name)) for name in ("start", "end"))
    step = timedelta(seconds=int(request.one("step")))
    if last < first or (last - first) / step > 11000:
        raise Stop(400)
    times = [first + step * number for number in range((last - first) // step + 1)]
    if request.one("query").startswith(("histogram_quantile(", "up")):
        values = [[at.timestamp(), "0.42"] for at in times] + [[last.timestamp(), "NaN"]]
        return _matrix([{"metric": {"route": "/orders"}, "values": values}])
    asked = PROMQL.fullmatch(request.one("query"))
    if not asked or bool(asked["rate"]) != asked["metric"].endswith("_total"):
        raise Stop(400)
    metric = asked["metric"]
    groups: dict[tuple[tuple[str, str], ...], list[dict[str, str]]] = {}
    for labels in SERIES.get(metric, []):
        if _chosen(labels, asked["matchers"]):
            names = asked["by"].split(", ") if asked["how"] else [*labels]
            groups.setdefault(tuple((name, labels[name]) for name in names), []).append(labels)
    found: list[Row] = []
    for key, members in groups.items():
        points = []
        for at in times:
            parts = [_value(metric, labels, at >= sim.at(TROUBLE)) for labels in members]
            total = sum(parts) / (len(parts) if asked["how"] == "avg" else 1)
            points.append([at.timestamp(), f"{total:g}"])
        found.append({"metric": dict(key), "values": points})
    return _matrix(found)

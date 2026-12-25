"""Tickets, documents, builds, releases, clouds, clusters and telemetry."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime

from .core import Request, Response, Simulator, Stop, reply, route, text

# Synthetic canaries. None of these may ever reach a model.
CANARIES = {
    "email": "canary.person@customer.example",
    "phone": "+36 30 555 0199",
    "secret": "ghp_canarycanarycanarycanarycanary0123",
    "ip": "203.0.113.77",
}
AWS_SECRET = "simulated-aws-secret"
AWS_ACCOUNT = "123456789012"


# --- Jira -------------------------------------------------------------------


@route("GET", r"/jira/rest/api/3/project/([^/]+)", "jira")
def jira_project(sim: Simulator, request: Request, key: str) -> Response:
    if key != "SHOP":
        raise Stop(404)
    return reply({"key": key})


@route("GET", r"/jira/rest/api/3/issue/([^/]+)", "jira")
def jira_issue(sim: Simulator, request: Request, key: str) -> Response:
    if key != "SHOP-12":
        raise Stop(404)
    paragraph = {
        "type": "paragraph",
        "content": [
            {"type": "text", "text": f"Only staff may cancel. Asked by {CANARIES['email']}."}
        ],
    }
    return reply(
        {
            "key": key,
            "fields": {
                "summary": "Protect order cancellation",
                "status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                "issuetype": {"name": "Story"},
                "priority": {"name": "High"},
                "description": {"type": "doc", "content": [paragraph]},
            },
        }
    )


# --- Azure Boards and Pipelines ----------------------------------------------


@route("GET", r"/azure-devops/_apis/projects/shop", "azure-devops")
def boards_project(sim: Simulator, request: Request) -> Response:
    return reply({"name": "shop"})


@route("GET", r"/azure-devops/shop/_apis/wit/workitems/(\d+)", "azure-devops")
def boards_item(sim: Simulator, request: Request, number: str) -> Response:
    if number != "77":
        raise Stop(404)
    return reply(
        {
            "id": 77,
            "fields": {
                "System.Title": "Rename customer to buyer",
                "System.State": "Closed",
                "System.WorkItemType": "User Story",
                "System.Description": "<div>Use <b>buyer</b> everywhere.</div><p>All services.</p>",
            },
        }
    )


@route("GET", r"/azure-devops/shop/_apis/build/definitions/(\d+)", "azure-devops")
def pipelines_definition(sim: Simulator, request: Request, number: str) -> Response:
    if number != "5":
        raise Stop(404)
    return reply({"id": 5})


@route("GET", r"/azure-devops/shop/_apis/build/builds", "azure-devops")
def pipelines_builds(sim: Simulator, request: Request) -> Response:
    storefront = sim.shop["storefront"].branches["main"]
    failing = sim.shop["orders"].branches.get("change/106")
    builds = [
        {
            "id": 900,
            "buildNumber": "20260101.1",
            "status": "completed",
            "result": "succeeded",
            "sourceVersion": storefront,
            "definition": {"name": "storefront"},
        },
        {
            "id": 901,
            "buildNumber": "20260101.2",
            "status": "completed",
            "result": "failed",
            "sourceVersion": failing,
            "definition": {"name": "orders"},
        },
    ]
    return reply({"value": builds})


@route("GET", r"/azure-devops/shop/_apis/build/builds/(\d+)/timeline", "azure-devops")
def pipelines_timeline(sim: Simulator, request: Request, number: str) -> Response:
    return reply(
        {"records": [{"type": "Task", "name": "dotnet test", "result": "failed", "log": {"id": 3}}]}
    )


@route("GET", r"/azure-devops/shop/_apis/build/builds/(\d+)/logs/(\d+)", "azure-devops")
def pipelines_log(sim: Simulator, request: Request, number: str, log: str) -> Response:
    return text(f"##[error] assertion failed for {CANARIES['email']}\n")


# --- Notion -------------------------------------------------------------------


def _rich(value: str) -> list[dict]:
    return [{"plain_text": value}]


@route("GET", r"/notion/v1/pages/([^/]+)", "notion")
def notion_page(sim: Simulator, request: Request, page: str) -> Response:
    if page != "page-ordering":
        raise Stop(404)
    title = {"type": "title", "title": _rich("Ordering handbook")}
    return reply({"id": page, "last_edited_time": "2026-01-01", "properties": {"Name": title}})


@route("GET", r"/notion/v1/blocks/([^/]+)/children", "notion")
def notion_blocks(sim: Simulator, request: Request, block: str) -> Response:
    def paragraph(value: str, **extra: object) -> dict:
        return {"type": "paragraph", "paragraph": {"rich_text": _rich(value)}, **extra}

    if block == "nested":
        return reply({"results": [paragraph("Nested rule.")], "has_more": False})
    if not request.one("start_cursor"):
        first = paragraph("Orders are immutable.", id="nested", has_children=True)
        return reply({"results": [first], "has_more": True, "next_cursor": "two"})
    return reply({"results": [paragraph("Cancelling keeps history.")], "has_more": False})


# --- TeamCity -------------------------------------------------------------------


@route("GET", r"/teamcity/app/rest/buildTypes/id:([^/]+)", "teamcity")
def teamcity_type(sim: Simulator, request: Request, name: str) -> Response:
    if name != "Shop_Orders":
        raise Stop(404)
    return reply({"id": name})


@route("GET", r"/teamcity/app/rest/builds", "teamcity")
def teamcity_builds(sim: Simulator, request: Request) -> Response:
    commit = request.one("locator").partition("version:")[2].partition(")")[0]
    number = {
        sim.shop["orders"].branches["main"]: None,
        sim.shop["orders"].branches.get("change/103"): "SUCCESS",
        sim.shop["orders"].branches.get("change/102"): "FAILURE",
    }.get(commit)
    if not number:
        return reply({"count": 0})
    build = {
        "id": 4242,
        "number": "17",
        "status": number,
        "state": "finished",
        "branchName": "feature",
    }
    return reply({"build": [build]})


@route("GET", r"/teamcity/app/rest/testOccurrences", "teamcity")
def teamcity_tests(sim: Simulator, request: Request) -> Response:
    return reply({"testOccurrence": [{"name": "OrderTests.Cancel_requires_staff"}]})


@route("GET", r"/teamcity/downloadBuildLog\.html", "teamcity")
def teamcity_log(sim: Simulator, request: Request) -> Response:
    head = "compiling\n" * 5000
    return text(
        head + f"login failed for {CANARIES['email']} from {CANARIES['ip']}\n"
        f"token={CANARIES['secret']}\ncalled {CANARIES['phone']}\n"
    )


# --- Octopus ---------------------------------------------------------------------


@route("GET", r"/octopus/api/Spaces-1/environments/all", "octopus")
def octopus_environments(sim: Simulator, request: Request) -> Response:
    names = {"Environments-1": "Staging", "Environments-2": "Production"}
    return reply([{"Id": key, "Name": value} for key, value in names.items()])


@route("GET", r"/octopus/api/Spaces-1/projects/orders", "octopus")
def octopus_project(sim: Simulator, request: Request) -> Response:
    return reply({"Id": "Projects-1", "Name": "Orders"})


@route("GET", r"/octopus/api/Spaces-1/deployments", "octopus")
def octopus_deployments(sim: Simulator, request: Request) -> Response:
    rows = [("3", "2", "2"), ("2", "1", "1"), ("1", "2", "1")]
    return reply(
        {
            "Items": [
                {
                    "Id": f"Deployments-{number}",
                    "EnvironmentId": f"Environments-{environment}",
                    "ReleaseId": f"Releases-{release}",
                    "TaskId": f"ServerTasks-{number}",
                }
                for number, environment, release in rows
            ]
        }
    )


@route("GET", r"/octopus/api/Spaces-1/tasks/([^/]+)", "octopus")
def octopus_task(sim: Simulator, request: Request, task: str) -> Response:
    return reply({"Id": task, "State": "Failed" if task.endswith("3") else "Success"})


@route("GET", r"/octopus/api/Spaces-1/tasks/([^/]+)/raw", "octopus")
def octopus_log(sim: Simulator, request: Request, task: str) -> Response:
    return text(f"rollout failed, notify {CANARIES['email']}")


@route("GET", r"/octopus/api/Spaces-1/releases/([^/]+)", "octopus")
def octopus_release(sim: Simulator, request: Request, release: str) -> Response:
    return reply({"Version": f"1.{release[-1]}.0"})


# --- AWS -------------------------------------------------------------------------


def _check_signature(request: Request, service: str) -> None:
    """Recompute Signature Version 4 exactly as AWS documents it."""
    parts = dict(
        item.strip().split("=", 1)
        for item in request.headers["authorization"].removeprefix("AWS4-HMAC-SHA256 ").split(",")
    )
    _, day, region, named, _ = parts["Credential"].split("/")
    names = parts["SignedHeaders"].split(";")
    canonical = "\n".join(
        [request.method, request.path, ""]
        + [f"{name}:{request.headers[name].strip()}" for name in names]
        + ["", ";".join(names), hashlib.sha256(request.body).hexdigest()]
    )
    scope = f"{day}/{region}/{named}/aws4_request"
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    message = f"AWS4-HMAC-SHA256\n{request.headers['x-amz-date']}\n{scope}\n{digest}"
    key = f"AWS4{AWS_SECRET}".encode()
    for part in (day, region, named, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    if named != service or "x-amz-security-token" not in names:
        raise Stop(403)
    if not hmac.compare_digest(expected, parts["Signature"]):
        raise Stop(403)


@route("POST", r"/", "aws")
def aws(sim: Simulator, request: Request) -> Response:
    target = request.headers.get("x-amz-target", "")
    if not target:
        _check_signature(request, "sts")
        account = sim.live.get("aws_account", AWS_ACCOUNT)
        space = "https://sts.amazonaws.com/doc/2011-06-15/"
        return text(
            f'<GetCallerIdentityResponse xmlns="{space}"><GetCallerIdentityResult>'
            f"<Account>{account}</Account></GetCallerIdentityResult></GetCallerIdentityResponse>",
            kind="text/xml",
        )
    _check_signature(request, "tagging")
    if request.json()["TagFilters"] != [{"Key": "service", "Values": ["orders"]}]:
        raise Stop(400)
    if not request.json()["PaginationToken"]:
        arn = f"arn:aws:sqs:eu-west-1:{AWS_ACCOUNT}:orders-placed"
        return reply({"ResourceTagMappingList": [{"ResourceARN": arn}], "PaginationToken": "next"})
    arn = f"arn:aws:lambda:eu-west-1:{AWS_ACCOUNT}:function:orders-mailer"
    return reply({"ResourceTagMappingList": [{"ResourceARN": arn}], "PaginationToken": ""})


# --- Azure and Google Cloud --------------------------------------------------------


@route("GET", r"/azure/subscriptions/([^/]+)/resourcegroups/([^/]+)", "azure")
def azure_group(sim: Simulator, request: Request, subscription: str, group: str) -> Response:
    if group != "shop-prod":
        raise Stop(404)
    return reply({"name": group})


@route("POST", r"/azure/providers/Microsoft\.ResourceGraph/resources", "azure")
def azure_graph(sim: Simulator, request: Request) -> Response:
    body = request.json()
    row = {"type": "microsoft.servicebus/namespaces", "location": "westeurope"}
    if "$skipToken" not in body["options"]:
        return reply({"data": [{"id": "/s/1", "name": "shop-bus", **row}], "$skipToken": "more"})
    return reply({"data": [{"id": "/s/2", "name": "shop-bus-dr", **row}]})


@route("GET", r"/gcp/v1/projects/shop-prod:searchAllResources", "gcp")
def gcp_assets(sim: Simulator, request: Request) -> Response:
    if request.one("pageSize") == "1":
        return reply({})
    name = "//pubsub.googleapis.com/projects/shop-prod/topics/orders"
    row = {"name": name, "assetType": "pubsub.googleapis.com/Topic", "location": "global"}
    if not request.one("pageToken"):
        return reply({"results": [row], "nextPageToken": "two"})
    return reply({"results": [row | {"displayName": "orders-copy"}]})


# --- Kubernetes and Helm --------------------------------------------------------------

NAMESPACE = "/kubernetes/{}/namespaces/shop"


@route("GET", NAMESPACE.format("apis/apps/v1") + r"/(\w+)", "kubernetes")
def workloads(sim: Simulator, request: Request, kind: str) -> Response:
    if kind != "deployments":
        return reply({"items": [], "metadata": {}})
    env = [{"name": name, "value": CANARIES["secret"]} for name in sim.live.get("env", ["DB_URL"])]
    container = {
        "image": "registry.example/orders@sha256:" + "a" * 64,
        "env": env,
        "envFrom": [{"configMapRef": {"name": "orders-settings"}}],
    }
    if sim.live.get("secret_env"):
        container["envFrom"].append({"secretRef": {"name": "orders-secrets"}})
    ready = sim.live.get("ready", 2)
    item = {
        "metadata": {"name": "orders-api", "generation": 3},
        "spec": {
            "replicas": 2,
            "template": {
                "metadata": {"labels": {"app": "orders"}},
                "spec": {"containers": [container]},
            },
        },
        "status": {"replicas": 2, "readyReplicas": ready, "observedGeneration": 3},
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


@route("GET", NAMESPACE.format("api/v1") + "/secrets", "kubernetes")
def secrets(sim: Simulator, request: Request) -> Response:
    if request.one("labelSelector") != "owner=helm":
        raise Stop(403)
    rows = []
    for version, status in ((1, "superseded"), (2, "deployed")):
        labels = {"name": "orders", "version": str(version), "status": status, "owner": "helm"}
        rows.append({"metadata": {"labels": labels}})
    if "PartialObjectMetadataList" not in request.headers["accept"] or sim.live.get("full_secrets"):
        rows = [row | {"data": {"release": CANARIES["secret"]}} for row in rows]
    return reply({"items": rows, "metadata": {}})


# --- Telemetry ---------------------------------------------------------------------------


@route("POST", r"/adx/v1/rest/query", "adx")
def adx(sim: Simulator, request: Request) -> Response:
    if not request.json()["properties"]["Options"]["request_readonly_hardline"]:
        raise Stop(400)
    columns = [{"ColumnName": "operation"}, {"ColumnName": "caller"}]
    rows = [["POST orders/{id}/cancel", CANARIES["email"]]]
    if sim.live.get("adx_partial"):
        rows.append({"Exceptions": ["partial"]})
    return reply({"Tables": [{"Columns": columns, "Rows": rows}]})


@route("GET", r"/prometheus/api/v1/query", "prometheus")
def prometheus(sim: Simulator, request: Request) -> Response:
    now = datetime.now(UTC).timestamp()
    series = [
        {"metric": {"route": "/orders", "client": CANARIES["ip"]}, "value": [now, "0.42"]},
        {"metric": {"route": "/orders/{id}"}, "value": [now, "NaN"]},
    ]
    return reply({"status": "success", "data": {"resultType": "vector", "result": series}})

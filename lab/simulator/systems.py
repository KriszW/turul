"""Clouds: AWS, Azure and Google Cloud."""

from __future__ import annotations

import hashlib
import hmac

from .company import CANARIES
from .core import Request, Response, Simulator, Stop, reply, route, text

__all__ = ["AWS_ACCOUNT", "CANARIES"]

AWS_SECRET = "simulated-aws-secret"
AWS_ACCOUNT = "123456789012"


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

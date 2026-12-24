"""Live, read-only workload topology and resource inventory."""

from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .sdk import MAX_FACTS, Facts, Options, ProviderError, Reader, register


class Kubernetes(Options):
    namespace: str = Field(max_length=63, pattern=r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
    workload: Literal["deployments", "statefulsets", "daemonsets"] = "deployments"


class _Metadata(BaseModel):
    model_config = ConfigDict(strict=True)

    namespace: str
    name: str = Field(min_length=1, max_length=253)
    resourceVersion: str = Field(min_length=1, max_length=256)


_labels = TypeAdapter(dict[str, str])
_images = TypeAdapter(list[str])
_count = TypeAdapter(int | None)


def _page(items: list) -> list:
    if not isinstance(items, list) or len(items) > MAX_FACTS:
        raise ProviderError("Invalid inventory page")
    return items


def _objects(page: dict, namespace: str):
    seen = set()
    for item in _page(page["items"]):
        meta = _Metadata.model_validate(item["metadata"])
        if meta.namespace != namespace or meta.name in seen:
            raise ProviderError("Unexpected Kubernetes object")
        seen.add(meta.name)
        yield meta, item


@register("kubernetes", Kubernetes)
async def kubernetes(reader: Reader, options: Kubernetes, revision: str | None):
    namespace = options.namespace
    params = {"limit": MAX_FACTS}
    services = await reader.json(f"/api/v1/namespaces/{namespace}/services", params=params)
    selectors = []
    for meta, service in _objects(services, namespace):
        spec = service["spec"]
        selector = spec.get("selector")
        if selector is not None and spec.get("type") != "ExternalName":
            terms = _labels.validate_python(selector, strict=True)
            if terms:
                selectors.append((meta, terms))

    workloads = await reader.json(
        f"/apis/apps/v1/namespaces/{namespace}/{options.workload}", params=params
    )
    facts = []
    for meta, workload in _objects(workloads, namespace):
        spec, status = workload["spec"], workload.get("status", {})
        template = spec["template"]
        labels = _labels.validate_python(template["metadata"].get("labels", {}), strict=True)
        images = [c["image"] for c in template["spec"]["containers"]]
        daemon = options.workload == "daemonsets"
        desired = status.get("desiredNumberScheduled") if daemon else spec.get("replicas")
        ready = status.get("numberReady" if daemon else "readyReplicas")
        facts.append(
            {
                "namespace": namespace,
                "workload": options.workload,
                "name": meta.name,
                "resource_version": meta.resourceVersion,
                "images": _images.validate_python(images, strict=True),
                "desired": _count.validate_python(desired, strict=True),
                "ready": _count.validate_python(ready, strict=True),
                "selector_matches": [
                    {"service": svc.name, "resource_version": svc.resourceVersion}
                    for svc, terms in selectors
                    if terms.items() <= labels.items()
                ],
                "more_services": bool(services.get("metadata", {}).get("continue")),
            }
        )
    return Facts(facts=facts)


class _Resource(BaseModel):
    model_config = ConfigDict(strict=True)

    scope: str
    id: str = Field(min_length=1)
    type: str = Field(min_length=1)
    location: str | None = None
    state: str | None = None


def _inventory(resources: list[_Resource]) -> Facts:
    if len({res.id for res in resources}) != len(resources):
        raise ProviderError("Duplicate inventory resource")
    return Facts(facts=[res.model_dump() for res in resources])


class Azure(Options):
    subscription: str = Field(
        pattern=r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )
    resource_group: str = Field(max_length=90, pattern=r"^[-\w.()]*[-\w()]$")


@register("azure", Azure)
async def azure(reader: Reader, options: Azure, revision: str | None):
    scope = f"/subscriptions/{options.subscription}/resourceGroups/{options.resource_group}"
    page = await reader.json(
        scope + "/resources",
        params={"api-version": "2021-04-01", "$top": MAX_FACTS, "$expand": "provisioningState"},
    )
    resources = []
    for row in _page(page["value"]):
        if not row["id"].casefold().startswith(scope.casefold() + "/providers/"):
            raise ProviderError("Unexpected Azure resource scope")
        resources.append(
            _Resource(
                scope=scope,
                id=row["id"],
                type=row["type"],
                location=row.get("location"),
                state=row.get("provisioningState"),
            )
        )
    return _inventory(resources)


class GCP(Options):
    project_number: str = Field(pattern=r"^[1-9][0-9]{0,19}$")


@register("gcp", GCP)
async def gcp(reader: Reader, options: GCP, revision: str | None):
    scope = f"projects/{options.project_number}"
    page = await reader.json(
        f"/v1/{scope}:searchAllResources",
        params={"pageSize": MAX_FACTS, "readMask": "name,assetType,project,location,state"},
    )
    resources = []
    # Protobuf JSON may omit an empty repeated field.
    for row in _page([] if page == {} else page["results"]):
        if row["project"] != scope:
            raise ProviderError("Unexpected GCP resource scope")
        resources.append(
            _Resource(
                scope=scope,
                id=row["name"],
                type=row["assetType"],
                location=row.get("location"),
                state=row.get("state"),
            )
        )
    return _inventory(resources)


class AWS(Options):
    account_id: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(pattern=r"^[a-z]{2}(-[a-z]+){1,3}-[0-9]+$", max_length=32)


class _Session(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    AccessKeyId: str = Field(pattern=r"^[A-Za-z0-9]+$", repr=False)
    SecretAccessKey: str = Field(pattern=r"^[!-~]+$", repr=False)
    SessionToken: str = Field(pattern=r"^[!-~]+$", repr=False)


@register("aws", AWS)
async def aws(reader: Reader, options: AWS, revision: str | None):
    try:
        from requests_aws4auth import AWS4Auth
    except ImportError:
        raise ProviderError("AWS signing dependency not installed") from None

    session = _Session.model_validate_json(reader.token, strict=True)
    signer = AWS4Auth(
        session.AccessKeyId,
        session.SecretAccessKey,
        options.region,
        "resource-explorer-2",
        session_token=session.SessionToken,
    )
    query = f"accountid:{options.account_id} region:{options.region}"
    request = httpx.Request(
        "POST",
        reader.endpoint + "/Search",
        json={"QueryString": query, "MaxResults": MAX_FACTS},
    )
    signer(request)
    page = await reader.json("/Search", auth=dict(request.headers), query_body=request.content)
    resources = []
    for row in _page(page["Resources"]):
        arn, _, _, region, account, _ = row["Arn"].split(":", 5)
        if (
            arn != "arn"
            or row["OwningAccountId"] != options.account_id
            or row["Region"] != options.region
            or account not in ("", options.account_id)
            or region not in ("", options.region)
        ):
            raise ProviderError("Unexpected AWS resource scope")
        resources.append(
            _Resource(
                scope=options.account_id,
                id=row["Arn"],
                type=row["ResourceType"],
                location=row["Region"],
            )
        )
    return _inventory(resources)

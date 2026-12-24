"""Live, read-only workload topology and resource inventory."""

from typing import Literal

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

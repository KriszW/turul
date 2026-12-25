"""Kubernetes workloads and Helm releases, without reading any configuration value."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from ..contracts import Fact, Slug
from ..errors import TurulError, Unavailable
from .sdk import FactProvider, FactQuery, HttpOptions, items, need, pick, register, segment

NAME = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"
METADATA_ONLY = "application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1"


class KubernetesOptions(HttpOptions):
    namespace: str = Field(pattern=NAME)
    workloads: dict[str, Slug] = Field(
        default_factory=dict,
        description="Which source provider holds the code each workload runs",
    )


@register
class Kubernetes(FactProvider):
    kind = "kubernetes"
    family = "runtime"
    options_model = KubernetesOptions
    KINDS = {
        "deployments": ("replicas", "readyReplicas"),
        "statefulsets": ("replicas", "readyReplicas"),
        "daemonsets": ("desiredNumberScheduled", "numberReady"),
    }

    def _list(self, group: str, resource: str, **params: Any) -> list[Any]:
        found: list[Any] = []
        path = f"{group}/namespaces/{self.options.namespace}/{resource}"
        while True:
            answer = self.http.json(path, params={"limit": 200, **params})
            found += items(answer, "items")
            token = pick(answer, "metadata", "continue")
            if not token:
                return found
            if len(found) > 5000:
                raise Unavailable("the namespace holds too many resources")
            params["continue"] = token

    def check(self) -> None:
        path = f"/apis/apps/v1/namespaces/{self.options.namespace}/deployments"
        self.http.json(path, params={"limit": 1})

    def facts(self, query: FactQuery) -> list[Fact]:
        services = self._list("/api/v1", "services")
        maps: dict[str, list[str] | None] = {}
        return [
            self._workload(kind.rstrip("s"), item, counts, services, maps)
            for kind, counts in self.KINDS.items()
            for item in self._list("/apis/apps/v1", kind)
        ]

    def _workload(
        self,
        kind: str,
        item: Any,
        counts: tuple[str, str],
        services: list[Any],
        maps: dict[str, list[str] | None],
    ) -> Fact:
        name = need(item, "metadata", "name")
        pod = pick(item, "spec", "template", default={})
        labels = pick(pod, "metadata", "labels", default={})
        containers = pick(pod, "spec", "containers", default=[])
        exposed = [
            need(service, "metadata", "name")
            for service in services
            if (selector := pick(service, "spec", "selector"))
            and all(labels.get(key) == value for key, value in selector.items())
        ]
        wanted = int(
            pick(item, "status", counts[0]) or pick(item, "spec", "replicas", default=0) or 0
        )
        ready = int(pick(item, "status", counts[1], default=0))
        observed = pick(item, "status", "observedGeneration", default=0)
        current = observed >= pick(item, "metadata", "generation", default=0)
        keys, complete = self._keys(containers, maps)
        return self.fact(
            "workload",
            f"{kind}/{name}",
            f"{self.options.namespace}/{kind}/{name}",
            attributes={
                "ready": ready,
                "desired": wanted,
                "rolled_out": current,
                "images": ", ".join(str(pick(c, "image", default="")) for c in containers),
                "services": ", ".join(exposed),
            },
            signal="workload_ready" if current and ready >= wanted else "workload_degraded",
            source=self.options.workloads.get(name),
            keys=keys,
            keys_complete=complete,
        )

    def _keys(
        self, containers: list[Any], maps: dict[str, list[str] | None]
    ) -> tuple[list[str], bool]:
        """Environment variable names. Secret keys cannot be listed without their values."""
        names: set[str] = set()
        complete = True
        for container in containers:
            names |= {need(item, "name") for item in pick(container, "env", default=[])}
            for source in pick(container, "envFrom", default=[]):
                reference = pick(source, "configMapRef", "name")
                if not reference:
                    complete = False
                    continue
                if reference not in maps:
                    maps[reference] = self._config_map(reference)
                keys = maps[reference]
                if keys is None:
                    complete = False
                else:
                    prefix = str(pick(source, "prefix", default=""))
                    names |= {prefix + key for key in keys}
        return sorted(names), complete

    def _config_map(self, name: str) -> list[str] | None:
        path = f"/api/v1/namespaces/{self.options.namespace}/configmaps/{segment(name)}"
        try:
            return list(pick(self.http.json(path), "data", default={}))
        except TurulError:
            return None


class HelmOptions(HttpOptions):
    namespace: str = Field(pattern=NAME)


@register
class Helm(FactProvider):
    """Release history from Secret labels. Secret data is never requested."""

    kind = "helm"
    family = "runtime"
    options_model = HelmOptions

    def _releases(self, limit: int) -> list[Any]:
        answer = self.http.json(
            f"/api/v1/namespaces/{self.options.namespace}/secrets",
            params={"labelSelector": "owner=helm", "limit": limit},
            headers={"Accept": METADATA_ONLY},
        )
        found = items(answer, "items")
        if any("data" in item for item in found if isinstance(item, dict)):
            raise Unavailable("the cluster ignored the metadata-only request")
        if limit > 1 and pick(answer, "metadata", "continue"):
            raise Unavailable("the namespace holds too many Helm releases")
        return found

    def check(self) -> None:
        self._releases(1)

    def facts(self, query: FactQuery) -> list[Fact]:
        latest: dict[str, tuple[int, dict[str, str]]] = {}
        for item in self._releases(500):
            labels = pick(item, "metadata", "labels", default={})
            name, version = labels.get("name"), str(labels.get("version", ""))
            if name and version.isdigit() and int(version) > latest.get(name, (0, {}))[0]:
                latest[name] = (int(version), labels)
        return [
            self.fact(
                "release",
                name,
                f"{self.options.namespace}/helm/{name}",
                attributes={"revision": version, "status": labels.get("status", "unknown")},
                signal={"deployed": "release_succeeded", "failed": "release_failed"}.get(
                    labels.get("status", ""), "release_pending"
                ),
            )
            for name, (version, labels) in sorted(latest.items())
        ]

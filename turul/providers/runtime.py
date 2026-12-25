"""Kubernetes workloads, their logs and events, and Helm releases.

Configuration values are never read, only the names of settings.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import Field

from ..contracts import Fact, Slug
from ..errors import NotFound, TurulError, Unavailable
from .sdk import (
    FactProvider,
    FactQuery,
    HttpOptions,
    RowQuery,
    Rows,
    Table,
    Tabular,
    iso,
    items,
    moment,
    need,
    pick,
    register,
    segment,
    select,
)

# The newest lines of one container and the most containers that one query reads.
MAX_LINES = 5000
MAX_KEPT = 2_000_000
MAX_CONTAINERS = 20
LOGS = ("time", "pod", "container", "message")
EVENTS = ("time", "type", "reason", "object", "count", "message")
NAME = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"
METADATA_ONLY = "application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1"


class KubernetesOptions(HttpOptions):
    namespace: str = Field(pattern=NAME)
    workloads: dict[str, Slug] = Field(
        default_factory=dict,
        description="Which source provider holds the code each workload runs",
    )


@register
class Kubernetes(FactProvider, Tabular):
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

    def _selectors(self) -> dict[str, str]:
        """How to find the pods of each workload, by its name such as ``deployment/shop``."""
        found = {}
        for kind in self.KINDS:
            for item in self._list("/apis/apps/v1", kind):
                name = need(item, "metadata", "name")
                if selector := _selector(pick(item, "spec", "selector", default={})):
                    found[f"{kind.rstrip('s')}/{name}"] = selector
        return found

    def tables(self) -> list[Table]:
        if self._known is None:
            self._known = self._selectors()
        logs = [Table(name, f"Container logs of {name}", LOGS) for name in sorted(self._known)]
        return [Table("events", "What the cluster reported", EVENTS), *logs]

    def __init__(self, *arguments: Any):
        super().__init__(*arguments)
        self._known: dict[str, str] | None = None

    def rows(self, query: RowQuery) -> Rows:
        table = self.table(query)
        if query.table == "events":
            return select(table.title, EVENTS, map(_event, self._list("/api/v1", "events")), query)
        assert self._known is not None
        pods = self._list("/api/v1", "pods", labelSelector=self._known[query.table])
        pods.sort(key=lambda pod: str(pick(pod, "metadata", "creationTimestamp")), reverse=True)
        runs = [run for pod in pods for run in _runs(pod)]
        cut = len(runs) > MAX_CONTAINERS
        lines: list[Mapping[str, Any]] = []
        for pod, container, previous in runs[:MAX_CONTAINERS]:
            found, more = self._log(pod, container, previous, query)
            lines += found
            cut = cut or more
        return select(table.title, LOGS, lines, query, cut)

    def _log(
        self, pod: str, container: str, previous: bool, query: RowQuery
    ) -> tuple[list[Mapping[str, Any]], bool]:
        """The newest lines of a container, and whether there can be older ones."""
        path = f"/api/v1/namespaces/{self.options.namespace}/pods/{segment(pod)}/log"
        params = {
            "container": container,
            "timestamps": "true",
            "sinceTime": iso(query.since),
            "tailLines": MAX_LINES,
        }
        if previous:
            params["previous"] = "true"
        try:
            text = self.http.tail(path, MAX_KEPT, params=params)
        except NotFound:
            # The pod was removed after it was listed, as in every rollout.
            return [], True
        except Unavailable:
            if previous:
                # The node has already removed what the container wrote before it restarted.
                return [], True
            raise
        lines = text.splitlines()
        cut = len(text.encode()) >= MAX_KEPT
        if cut:
            lines = lines[1:]
        found: list[Mapping[str, Any]] = []
        for line in lines:
            when, _, message = line.partition(" ")
            row = {"time": moment(when), "pod": pod, "container": container, "message": message}
            found.append(row)
        return found, cut or len(lines) >= MAX_LINES

    def _config_map(self, name: str) -> list[str] | None:
        path = f"/api/v1/namespaces/{self.options.namespace}/configmaps/{segment(name)}"
        try:
            return list(pick(self.http.json(path), "data", default={}))
        except TurulError:
            return None


def _selector(selector: Any) -> str:
    """A label selector as the text that a listing takes."""
    parts = [f"{key}={value}" for key, value in pick(selector, "matchLabels", default={}).items()]
    for rule in pick(selector, "matchExpressions", default=[]):
        key, how = need(rule, "key"), pick(rule, "operator")
        values = ",".join(map(str, pick(rule, "values", default=[])))
        written = {
            "In": f"{key} in ({values})",
            "NotIn": f"{key} notin ({values})",
            "Exists": key,
            "DoesNotExist": f"!{key}",
        }
        if how not in written:
            raise Unavailable("a workload selects its pods in an unknown way")
        parts.append(written[how])
    return ",".join(parts)


def _runs(pod: Any) -> Iterator[tuple[str, str, bool]]:
    """Each container that has written something, and its run before the last restart."""
    name = need(pod, "metadata", "name")
    for kind in ("containerStatuses", "initContainerStatuses"):
        for status in pick(pod, "status", kind, default=[]):
            container = need(status, "name")
            restarted = int(pick(status, "restartCount", default=0)) > 0
            if restarted or pick(status, "state", "waiting") is None:
                yield name, container, False
            if restarted:
                yield name, container, True


def _event(item: Any) -> dict[str, Any]:
    about = pick(item, "involvedObject", default={})
    at = (
        pick(item, "lastTimestamp")
        or pick(item, "eventTime")
        or pick(item, "metadata", "creationTimestamp")
    )
    return {
        "time": moment(at),
        "type": pick(item, "type", default=""),
        "reason": pick(item, "reason", default=""),
        "object": f"{pick(about, 'kind', default='')}/{pick(about, 'name', default='')}".lower(),
        "count": pick(item, "count", default=1),
        "message": pick(item, "message", default=""),
    }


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

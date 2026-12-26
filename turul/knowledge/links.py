"""The links between places in code: who calls, reads, extends, sends to or requests what."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from ..intelligence.conventions import plain
from ..intelligence.graph import ORDER, Quality, Site, SourceGraph, World
from ..intelligence.model import Entity
from ..intelligence.rules import label

Kind = Literal["definition", "call", "read", "use", "extends", "message", "request", "setting"]
KINDS: dict[str, Kind] = {"call": "call", "construct": "call", "read": "read", "use": "use"}


@dataclass(frozen=True, slots=True)
class End:
    """One place in the code that takes part in a link."""

    name: str
    source: str
    path: str
    first: int
    last: int
    test: bool = False
    # Everything people may call it, in a form that ignores case and punctuation.
    names: frozenset[str] = field(default=frozenset(), compare=False)


@dataclass(frozen=True, slots=True)
class Link:
    """``origin`` calls, reads, extends, sends to or requests ``target``.

    An end is None when it is in no repository of the profile.
    """

    kind: Kind
    name: str
    origin: End | None
    target: End | None
    quality: Quality = "exact"

    @property
    def crosses(self) -> bool:
        return bool(self.origin and self.target and self.origin.source != self.target.source)


def links(world: World) -> list[Link]:
    """Every link of some repositories, each once."""
    return [*dict.fromkeys(_found(world))]


def _found(world: World) -> Iterator[Link]:
    for graph in world.graphs.values():
        for entity in graph.entities.values():
            if entity.kind in ("type", "function", "endpoint", "variable", "field"):
                end = _entity(world, graph.source, entity)
                yield Link("definition", end.name, None, end)
        for reference, resolution in world.links(graph):
            site = Site(graph.source, reference)
            if reference.kind == "config":
                origin = _site(world, site)
                name = reference.name or _constant(world, graph, site)
                if name:
                    yield Link("setting", name, origin, None)
            elif resolution.status == "resolved" and reference.kind in KINDS:
                target = world.graphs[resolution.source].entities[resolution.targets[0]]
                end = _entity(world, resolution.source, target)
                origin = _site(world, site)
                if (origin.source, origin.name) != (end.source, end.name):
                    kind = KINDS[reference.kind]
                    yield Link(kind, end.name, origin, end, resolution.quality)
    for (source, key), found in world.implementers.items():
        base = _entity(world, source, world.graphs[source].entities[key])
        for other, entity in found:
            yield Link("extends", base.name, _entity(world, other, entity), base)
    yield from _messages(world)
    for site, path in world.requests:
        method = site.reference.method or "ANY"
        origin = _site(world, site)
        serving = world.serving(method, path)
        for source, endpoint in serving:
            yield Link(
                "request",
                f"{method} {path}",
                origin,
                _entity(world, source, endpoint),
                "exact" if source == site.source else "inferred",
            )
        if not serving:
            yield Link("request", f"{method} {path}", origin, None)


def _messages(world: World) -> Iterator[Link]:
    for topic in world.topics.values():
        name = topic.name.removeprefix("type:")
        senders = [_site(world, site, payload=True) for site in topic.publishers]
        receivers = [_site(world, site, payload=True) for site in topic.subscribers]
        for origin in senders or [None]:
            for target in receivers or [None]:
                crossing = origin and target and origin.source != target.source
                yield Link("message", name, origin, target, "inferred" if crossing else "exact")


def message_fields(world: World) -> Iterator[tuple[str, str, End]]:
    """Who sends or reads each field of a message, by every name that its type has."""
    for topic in world.topics.values():
        sent = [(site, shape) for site in topic.publishers if (shape := world.payload(site))]
        received = [(site, *world.consumed(site)) for site in topic.subscribers]
        shapes = [*(shape for _, shape in sent), *(shape for _, shape, _ in received if shape)]
        names = {plain(label(shape.entity)) for shape in shapes}
        uses = [(site, {*shape.fields}) for site, shape in sent]
        uses += [(site, {plain(read.name) for read in reads}) for site, _, reads in received]
        for site, keys in uses:
            end = _site(world, site)
            yield from ((name, key, end) for name in names for key in keys)


def _constant(world: World, graph: SourceGraph, site: Site) -> str:
    file = graph.files[site.reference.path]
    return world.constant(graph, file, site.reference.origin, site.reference.text)


def _entity(world: World, source: str, entity: Entity) -> End:
    graph = world.graphs[source]
    names = {label(entity), *label(entity).split(".")}
    if entity.kind == "endpoint" and (handler := graph.entities.get(entity.container)):
        names |= {label(handler), *label(handler).split(".")}
    return End(
        label(entity),
        source,
        entity.path,
        entity.line,
        entity.end_line,
        graph.is_test(entity.key),
        frozenset(map(plain, names)),
    )


def _site(world: World, site: Site, payload: bool = False) -> End:
    """Where something is used, under the name of the code around it."""
    graph = world.graphs[site.source]
    owner = _entity(world, site.source, graph.entities[site.reference.origin])
    names = owner.names
    if payload and (shape := world.payload(site)):
        names |= {plain(label(shape.entity))}
    return End(
        owner.name,
        site.source,
        site.reference.path,
        site.reference.line,
        site.reference.end_line,
        owner.test,
        names,
    )


def ordered(links: Iterable[Link]) -> list[Link]:
    """What people most likely ask about comes first."""

    def place(link: Link) -> tuple:
        end = link.origin or link.target
        assert end
        return (
            link.kind != "definition",
            not link.crosses,
            any(item and item.test for item in (link.origin, link.target)),
            ORDER.index(link.quality),
            link.kind,
            (end.source, end.path, end.first),
        )

    return sorted(links, key=place)


__all__ = ["End", "Kind", "Link", "links", "message_fields", "ordered"]

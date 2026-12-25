"""How code is connected, within and across repositories: calls, messages and requests.

Files are parsed when a question needs them. The result is stored by content, so the next
question only parses what changed.
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from importlib.metadata import distributions
from itertools import batched
from pathlib import Path
from typing import Literal

from .. import intelligence
from ..errors import TurulError
from ..intelligence.conventions import plain, route, same_route
from ..intelligence.graph import ORDER, Quality, Site, SourceGraph, World
from ..intelligence.isolated import Parsers, packed, thawed
from ..intelligence.languages import is_manifest, read_manifest, walker_for
from ..intelligence.model import Entity, FileGraph
from ..intelligence.rules import label
from ..storage import Files
from .library import Document, Library

BATCH = 200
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


@cache
def parser_version() -> str:
    """Changes whenever stored results may no longer be what the parser would say."""
    root = Path(intelligence.__file__).parent
    found = hashlib.sha256()
    for path in sorted([*root.glob("languages/*.py"), root / "model.py", root / "conventions.py"]):
        found.update(path.read_bytes())
    versions = sorted(
        f"{item.name}={item.version}" for item in distributions() if "tree" in item.name.lower()
    )
    found.update(repr(versions).encode())
    return found.hexdigest()


class Relations:
    def __init__(self, library: Library, files: Files, alive: Callable[[], None] = lambda: None):
        self._library = library
        self._files = files
        self._alive = alive
        self.gaps: list[str] = []
        graphs = []
        by_source: dict[str, list[Document]] = {name: [] for name in library.revisions}
        for document in library.documents.values():
            if document.file is not None:
                by_source[document.source].append(document)
        with Parsers(alive) as parsers:
            for source, documents in by_source.items():
                try:
                    graphs.append(self._graph(source, documents, parsers))
                except TurulError as error:
                    self.gaps.append(f"{source}: relationships are unknown. {error.message}")
        alive()
        self._world = World(graphs)
        self.links = [*dict.fromkeys(self._links())]

    def _graph(self, source: str, documents: list[Document], parsers: Parsers) -> SourceGraph:
        manifests = [item for item in documents if is_manifest(item.entry.path)]
        settings: dict[str, str] = {}
        for (_, path), text in sorted(self._library.texts(manifests).items()):
            settings |= read_manifest(path, text.encode())
        scope = hashlib.sha256(
            repr((parser_version(), sorted(settings.items()))).encode()
        ).hexdigest()[:24]

        code = {
            item.file: item
            for item in documents
            if item.file is not None and walker_for(item.entry.path)
        }
        parsed: dict[str, FileGraph] = {}
        for data in self._files.graphs(code, scope).values():
            graph = thawed(zlib.decompress(data))
            parsed[graph.path] = graph
        fresh = [item for item in code.values() if item.entry.path not in parsed]
        for batch in batched(fresh, BATCH, strict=False):
            self._alive()
            texts = [
                (path, text.encode()) for (_, path), text in self._library.texts(batch).items()
            ]
            numbers = {item.entry.path: item.file for item in batch}
            graphs = parsers(texts, settings)
            self._files.add_graphs(
                scope,
                [
                    (numbers[graph.path], zlib.compress(packed(graph)))
                    for graph in graphs
                    # A parser that was stopped may do better next time.
                    if graph.module or not graph.broken
                ],
            )
            parsed |= {graph.path: graph for graph in graphs}
        if broken := sum(graph.broken for graph in parsed.values()):
            files = "1 file" if broken == 1 else f"{broken} files"
            self.gaps.append(f"{source}: {files} could not be parsed, so links may be missing")
        return SourceGraph(source, self._library.revisions[source], parsed, settings)

    # --- links --------------------------------------------------------------------------

    def _links(self) -> Iterator[Link]:
        world = self._world
        for graph in world.graphs.values():
            for entity in graph.entities.values():
                if entity.kind in ("type", "function", "endpoint", "variable", "field"):
                    end = self._entity(graph.source, entity)
                    yield Link("definition", end.name, None, end)
            for reference, resolution in world.links(graph):
                site = Site(graph.source, reference)
                if reference.kind == "config":
                    origin = self._site(site)
                    name = reference.name or self._constant(graph, site)
                    if name:
                        yield Link("setting", name, origin, None)
                elif resolution.status == "resolved" and reference.kind in KINDS:
                    target = world.graphs[resolution.source].entities[resolution.targets[0]]
                    end = self._entity(resolution.source, target)
                    origin = self._site(site)
                    if (origin.source, origin.name) != (end.source, end.name):
                        kind = KINDS[reference.kind]
                        yield Link(kind, end.name, origin, end, resolution.quality)
        for (source, key), found in world.implementers.items():
            base = self._entity(source, world.graphs[source].entities[key])
            for other, entity in found:
                yield Link("extends", base.name, self._entity(other, entity), base)
        yield from self._messages()
        for site, path in world.requests:
            method = site.reference.method or "ANY"
            origin = self._site(site)
            serving = world.serving(method, path)
            for source, endpoint in serving:
                yield Link(
                    "request",
                    f"{method} {path}",
                    origin,
                    self._entity(source, endpoint),
                    "exact" if source == site.source else "inferred",
                )
            if not serving:
                yield Link("request", f"{method} {path}", origin, None)

    def _messages(self) -> Iterator[Link]:
        for topic in self._world.topics.values():
            name = topic.name.removeprefix("type:")
            senders = [self._site(site, payload=True) for site in topic.publishers]
            receivers = [self._site(site, payload=True) for site in topic.subscribers]
            for origin in senders or [None]:
                for target in receivers or [None]:
                    crossing = origin and target and origin.source != target.source
                    yield Link("message", name, origin, target, "inferred" if crossing else "exact")

    def _constant(self, graph: SourceGraph, site: Site) -> str:
        file = graph.files[site.reference.path]
        return self._world.constant(graph, file, site.reference.origin, site.reference.text)

    def _entity(self, source: str, entity: Entity) -> End:
        graph = self._world.graphs[source]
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

    def _site(self, site: Site, payload: bool = False) -> End:
        """Where something is used, under the name of the code around it."""
        graph = self._world.graphs[site.source]
        owner = self._entity(site.source, graph.entities[site.reference.origin])
        names = owner.names
        if payload and (shape := self._world.payload(site)):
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

    # --- questions ----------------------------------------------------------------------

    def about(self, name: str) -> list[Link]:
        """Everything linked to a type, function, topic, setting or route."""
        method, _, rest = name.strip().partition(" ")
        path = route(rest if rest.startswith("/") else name) if "/" in name else None
        if path:
            wanted = method.upper() if rest.startswith("/") else None
            return _ordered(link for link in self.links if _on_route(link, wanted, path))
        key = plain(name)
        found = _ordered(
            link
            for link in self.links
            if key
            and (
                plain(link.name) == key
                or any(end and key in end.names for end in (link.origin, link.target))
            )
        )
        # The members of a type are the least interesting thing about it.
        return sorted(found, key=lambda link: link.kind == "definition" and _member(link, key))

    def between(self, source: str | None = None) -> list[Link]:
        """What connects one repository with the others, or all of them."""
        return _ordered(
            link
            for link in self.links
            if link.crosses
            and link.origin
            and link.target
            and source in (None, link.origin.source, link.target.source)
        )


def _member(link: Link, key: str) -> bool:
    return not plain(link.name).endswith(key)


def _on_route(link: Link, method: str | None, path: str) -> bool:
    ends = [link.name] if link.kind == "request" else []
    ends += [end.name for end in (link.target,) if end and " /" in end.name]
    for name in ends:
        known, _, served = name.partition(" ")
        if method not in (None, known) and "ANY" not in (known, method):
            continue
        if same_route(served, path) or same_route(path, served):
            return True
    return False


def _ordered(links: Iterable[Link]) -> list[Link]:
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


__all__ = ["End", "Link", "Relations", "parser_version"]

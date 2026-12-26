"""How code is connected, within and across repositories: calls, messages and requests.

Files are parsed when a question needs them. The result is stored by content, so the next
question only parses what changed.
"""

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.metadata import distributions
from itertools import batched
from pathlib import Path

from .. import intelligence
from ..errors import TurulError
from ..intelligence.conventions import plain, route, same_route
from ..intelligence.graph import SourceGraph, World
from ..intelligence.isolated import Parsers, packed, thawed
from ..intelligence.languages import is_manifest, read_manifest, walker_for
from ..intelligence.model import FileGraph
from ..storage import Files
from .library import Document, Library
from .links import End, Link, links, ordered

BATCH = 200


@dataclass(frozen=True, slots=True)
class Code:
    """What the files of one revision declare and use."""

    files: dict[str, FileGraph]
    # What manifests say, such as the names of packages.
    settings: dict[str, str]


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
        # The code of every repository as it is now.
        self.graphs: dict[str, SourceGraph] = {}
        self._parsed: dict[tuple[str, int], FileGraph] = {}
        by_source: dict[str, list[Document]] = {name: [] for name in library.revisions}
        for document in library.documents.values():
            if document.file is not None:
                by_source[document.source].append(document)
        with Parsers(alive) as parsers:
            for source, documents in by_source.items():
                try:
                    code = self.parse(documents, parsers)
                except TurulError as error:
                    self.gaps.append(f"{source}: relationships are unknown. {error.message}")
                    continue
                if broken := sum(graph.broken for graph in code.files.values()):
                    files_ = "1 file" if broken == 1 else f"{broken} files"
                    self.gaps.append(
                        f"{source}: {files_} could not be parsed, so links may be missing"
                    )
                revision = library.revisions[source]
                self.graphs[source] = SourceGraph(source, revision, code.files, code.settings)
        alive()
        self.links = links(World(self.graphs.values()))

    def parse(
        self,
        documents: Iterable[Document],
        parsers: Parsers,
        pending: Mapping[str, str] | None = None,
    ) -> Code:
        """The code of one revision. ``pending`` has files that no repository has yet.

        Those take the place of the committed ones, and nothing of them is stored.
        """
        pending = pending or {}
        documents = [item for item in documents if item.entry.path not in pending]
        manifests = self._library.texts(item for item in documents if is_manifest(item.entry.path))
        texts = {path: text for (_, path), text in manifests.items()}
        texts |= {path: text for path, text in pending.items() if is_manifest(path)}
        settings: dict[str, str] = {}
        for path, text in sorted(texts.items()):
            settings |= read_manifest(path, text.encode())
        scope = hashlib.sha256(
            repr((parser_version(), sorted(settings.items()))).encode()
        ).hexdigest()[:24]

        code = {
            item.file: item
            for item in documents
            if item.file is not None and walker_for(item.entry.path)
        }
        unknown = [number for number in code if (scope, number) not in self._parsed]
        for number, data in self._files.graphs(unknown, scope).items():
            self._parsed[(scope, number)] = thawed(zlib.decompress(data))
        fresh = [item for number, item in code.items() if (scope, number) not in self._parsed]
        for batch in batched(fresh, BATCH, strict=False):
            self._alive()
            numbers = {item.entry.path: item.file for item in batch if item.file is not None}
            graphs = parsers(
                [(path, text.encode()) for (_, path), text in self._library.texts(batch).items()],
                settings,
            )
            self._files.add_graphs(
                scope,
                [
                    (numbers[graph.path], zlib.compress(packed(graph)))
                    for graph in graphs
                    # A parser that was stopped may do better next time.
                    if graph.module or not graph.broken
                ],
            )
            self._parsed |= {(scope, numbers[graph.path]): graph for graph in graphs}
        mine = [(path, text.encode()) for path, text in pending.items() if walker_for(path)]
        # A file that is too large or not text has no facts.
        known = [self._parsed.get((scope, number)) for number in code]
        graphs = [*filter(None, known), *(parsers(mine, settings) if mine else [])]
        return Code({graph.path: graph for graph in graphs}, settings)

    def about(self, name: str) -> list[Link]:
        """Everything linked to a type, function, topic, setting or route."""
        method, _, rest = name.strip().partition(" ")
        path = route(rest if rest.startswith("/") else name) if "/" in name else None
        if path:
            wanted = method.upper() if rest.startswith("/") else None
            return ordered(link for link in self.links if _on_route(link, wanted, path))
        key = plain(name)
        found = ordered(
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
        return ordered(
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


__all__ = ["Code", "End", "Link", "Relations", "parser_version"]

"""From the files of two revisions to two comparable source graphs."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from .graph import SourceGraph
from .languages import is_manifest, parse_file, read_manifest, walker_for
from .model import FileGraph


@dataclass(slots=True)
class Snapshot:
    """The supported files of one revision, plus what could not be loaded."""

    revision: str
    files: Mapping[str, bytes]
    unsupported: int = 0
    oversized: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Analyzed:
    base: SourceGraph
    head: SourceGraph
    # Files with syntax errors on each side.
    unparsed: tuple[list[str], list[str]]


def supported(path: str) -> bool:
    return walker_for(path) is not None or is_manifest(path)


Parse = Callable[[Sequence[tuple[str, bytes]], dict[str, str]], list[FileGraph]]


def parse_here(files: Sequence[tuple[str, bytes]], settings: dict[str, str]) -> list[FileGraph]:
    """For source that is trusted, such as fixtures. Everything else uses ``isolated.Parsers``."""
    return [parse_file(path, data, settings) for path, data in files]


class Analyzer:
    """Parses each distinct file once, however many revisions contain it."""

    def __init__(self, parse: Parse = parse_here) -> None:
        self._parse_files = parse
        self._parsed: dict[tuple[str, str, str], FileGraph] = {}

    def pair(self, source: str, base: Snapshot, head: Snapshot) -> Analyzed:
        before = self._parse(base)
        after = before if head.files == base.files else self._parse(head)
        unparsed = (_broken(before), _broken(after))
        hidden = {*base.oversized, *head.oversized}
        for path in {*unparsed[0], *unparsed[1], *hidden}:
            # A partial view of one side would look like deleted code, so both
            # sides use whichever version can be read completely.
            readable = next(
                (
                    side[path]
                    for side in (after, before)
                    if path in side and not side[path].broken and path not in hidden
                ),
                None,
            )
            for side in (before, after):
                side.pop(path, None)
                if readable:
                    side[path] = readable
        left = SourceGraph(source, base.revision, before, _settings(base.files))
        if head.revision == base.revision or (before == after and head.files == base.files):
            return Analyzed(left, left, unparsed)
        right = SourceGraph(source, head.revision, after, _settings(head.files))
        return Analyzed(left, right, unparsed)

    def _parse(self, snapshot: Snapshot) -> dict[str, FileGraph]:
        settings = _settings(snapshot.files)
        scope = repr(sorted(settings.items()))
        keys = {
            path: (path, hashlib.sha256(data).hexdigest(), scope)
            for path, data in snapshot.files.items()
            if walker_for(path)
        }
        fresh = [path for path, key in keys.items() if key not in self._parsed]
        graphs = self._parse_files([(path, snapshot.files[path]) for path in fresh], settings)
        for path, graph in zip(fresh, graphs, strict=True):
            self._parsed[keys[path]] = graph
        return {path: self._parsed[key] for path, key in keys.items()}


def _broken(files: Mapping[str, FileGraph]) -> list[str]:
    return sorted(path for path, file in files.items() if file.broken)


def _settings(files: Mapping[str, bytes]) -> dict[str, str]:
    found: dict[str, str] = {}
    for path, data in sorted(files.items()):
        if is_manifest(path):
            found |= read_manifest(path, data)
    return found

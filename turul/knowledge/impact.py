"""What a change means for the code of all repositories of a profile.

The changed repositories are compared before and after, and every other one takes part as it
is now. Nothing here asks a model.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from ..access import named
from ..errors import TurulError, Unavailable
from ..intelligence.compare import Change
from ..intelligence.conventions import plain
from ..intelligence.graph import SourceGraph
from ..intelligence.isolated import Parsers
from ..intelligence.languages import walker_for
from ..intelligence.model import FileGraph
from ..intelligence.rules import Comparison, Side, label
from ..providers.sdk import FileEntry
from .library import MAX_FILE, Document, Library, decoded, searchable
from .links import End, links, message_fields
from .relations import Relations

NAMED_FILES = 5
Problem = Literal["", "could not be read", "could not be parsed", "is too large or not text"]


@dataclass(frozen=True, slots=True)
class Target:
    """What one repository has before and after a change."""

    source: str
    base: str
    head: str


@dataclass(frozen=True, slots=True)
class FileChange:
    source: str
    path: str
    kind: Literal["added", "removed", "changed", "moved"]
    # Where a moved file was before.
    previous: str = ""
    # Why the two versions could not be compared.
    problem: Problem = ""


class Impact:
    """The first target is the change in question. The others are deployed together with it."""

    def __init__(
        self,
        library: Library,
        relations: Relations,
        targets: Sequence[Target],
        pending: Mapping[str, str | None] | None = None,
        alive: Callable[[], None] = lambda: None,
    ):
        """``pending`` has files of the first target that are not committed: their text, or
        None for a deleted one."""
        self._library = library
        self._relations = relations
        self._alive = alive
        self.gaps: list[str] = []
        self.files: list[FileChange] = []
        self._versions: dict[tuple[str, Side], dict[str, Document]] = {}
        # Uncommitted text by path. None when it is too large or not text.
        self._pending: dict[str, str | None] = {}
        self._primary = targets[0].source
        pairs = {name: (graph, graph) for name, graph in relations.graphs.items()}
        with Parsers(alive) as parsers:
            for target in targets:
                alive()
                if target.source not in library.revisions:
                    raise Unavailable(f"{target.source}: its files could not be listed")
                mine = pending if target is targets[0] else None
                try:
                    pairs[target.source] = self._pair(target, mine or {}, parsers)
                except TurulError as error:
                    raise named(target.source, error) from None
        alive()
        self.comparison = Comparison(self._primary, pairs)
        self._users: dict[tuple, list[End]] | None = None

    # --- comparing ----------------------------------------------------------------------

    def _pair(
        self, target: Target, pending: Mapping[str, str | None], parsers: Parsers
    ) -> tuple[SourceGraph, SourceGraph]:
        name = target.source
        before = self._version(name, target.base)
        after = dict(self._version(name, target.head))
        self._lay_over(target, before, after, pending)
        self._versions[(name, "base")] = before
        self._versions[(name, "head")] = after

        known = self._relations.graphs.get(name)
        is_known = known is not None and target.base == self._library.revisions[name]
        if known and is_known:
            left, settings = known.files, known.settings
        else:
            code = self._relations.parse(before.values(), parsers)
            left, settings = code.files, code.settings
        self._alive()
        texts = {path: text for path, text in self._pending.items() if text is not None}
        own = texts if name == self._primary else {}
        code = self._relations.parse(after.values(), parsers, own)
        right = code.files

        changes = _changes(name, before, after)
        problems = {
            change.path: problem
            for change in changes
            if (problem := self._problem(change.path, (before, left), (after, right)))
        }
        self.files += [
            FileChange(name, item.path, item.kind, item.previous, problems.get(item.path, ""))
            for item in changes
        ]
        if problems:
            # Half of a file would look like deleted code, so both sides get the version that
            # can be read completely.
            left, right = dict(left), dict(right)
            for path in problems:
                found = (right.pop(path, None), left.pop(path, None))
                if whole := next((item for item in found if item and not item.broken), None):
                    left[path] = right[path] = whole
            self._name(name, problems)
        elif known and is_known:
            if not changes and settings == code.settings:
                return known, known
            return known, SourceGraph(name, target.head, right, code.settings)
        return (
            SourceGraph(name, target.base, left, settings),
            SourceGraph(name, target.head, right, code.settings),
        )

    def _version(self, name: str, revision: str) -> dict[str, Document]:
        documents, gaps = self._library.version(name, revision)
        self.gaps += [gap for gap in gaps if gap not in self.gaps]
        return {item.entry.path: item for item in documents}

    def _lay_over(
        self,
        target: Target,
        before: Mapping[str, Document],
        after: dict[str, Document],
        pending: Mapping[str, str | None],
    ) -> None:
        offered = {
            path: text
            for path, text in pending.items()
            if self._library.offered(target.source, path)
        }
        known = self._library.texts(before[path] for path in offered if path in before)
        for path, text in offered.items():
            if text is None:
                after.pop(path, None)
                continue
            data = text.encode("utf-8", "replace")
            shown = decoded(data) if len(data) <= MAX_FILE else None
            if shown is not None and shown == known.get((target.source, path)):
                after[path] = before[path]
                continue
            digest = f"uncommitted:{hashlib.sha256(data).hexdigest()}"
            entry = FileEntry(path=path, digest=digest, size=len(data))
            after[path] = Document(target.source, target.head, entry)
            self._pending[path] = shown

    def _problem(
        self, path: str, *sides: tuple[Mapping[str, Document], Mapping[str, FileGraph]]
    ) -> Problem:
        if not walker_for(path) or not searchable(path):
            return ""
        found: Problem = ""
        for documents, graphs in sides:
            document = documents.get(path)
            if document is None:
                continue
            is_pending = document.entry.digest.startswith("uncommitted:")
            if document.file is None and not is_pending:
                return "could not be read"
            if path not in graphs:
                return "is too large or not text"
            if graphs[path].broken:
                found = "could not be parsed"
        return found

    def _name(self, source: str, problems: Mapping[str, Problem]) -> None:
        shown = [*problems.items()][:NAMED_FILES]
        self.gaps += [
            f"{source}: {path} {problem}, so its versions were not compared"
            for path, problem in shown
        ]
        if more := len(problems) - len(shown):
            files = "1 more file was" if more == 1 else f"{more} more files were"
            self.gaps.append(f"{source}: {files} not compared for the same reasons")

    # --- questions ----------------------------------------------------------------------

    def text(self, source: str, side: Side, path: str) -> str | None:
        """A file before or after the change, or None if there is no text to show."""
        versions = self._versions.get((source, side))
        if versions is None:
            document = self._library.documents.get((source, path))
        else:
            document = versions.get(path)
        if document is None:
            return None
        if document.entry.digest.startswith("uncommitted:"):
            return self._pending.get(path)
        return self._library.texts([document]).get((source, path))

    def users(self, change: Change) -> list[End]:
        """The code that used something before it was changed, other repositories first."""
        entity = change.before
        if entity is None:
            return []
        if self._users is None:
            self._users = self._all_users()
        graph = self.comparison.pairs[change.source][0]
        found: list[End] = []
        about = [entity]
        if entity.kind == "function":
            # A handler is used by whoever requests its endpoint.
            about += [
                item
                for item in graph.entities.values()
                if item.kind == "endpoint" and item.container == entity.key
            ]
        for item in about:
            found += self._users.get((change.source, item.path, item.line, label(item)), [])
        if entity.kind == "type":
            found += self._users.get(("message", plain(label(entity))), [])
        if entity.kind == "field" and (shape := graph.entities.get(entity.container)):
            key = plain(entity.wire or entity.name)
            found += self._users.get(("field", plain(label(shape)), key), [])
        unique = {
            (end.source, end.path, end.name): end
            for end in found
            if (end.source, end.path) != (change.source, entity.path)
            or not entity.line <= end.first <= entity.end_line
        }
        return sorted(
            unique.values(),
            key=lambda end: (
                end.source == change.source,
                end.test,
                end.source,
                end.path,
                end.first,
            ),
        )

    def _all_users(self) -> dict[tuple, list[End]]:
        now = self._relations.graphs
        base = self.comparison.base.graphs
        same = len(now) == len(base) and all(base[name] is graph for name, graph in now.items())
        found: dict[tuple, list[End]] = defaultdict(list)
        for link in self._relations.links if same else links(self.comparison.base):
            if link.kind == "message":
                ends = [end for end in (link.target, link.origin) if end]
                for name in {name for end in ends for name in end.names}:
                    found[("message", name)] += ends
            elif link.origin and link.target:
                end = link.target
                found[(end.source, end.path, end.first, end.name)].append(link.origin)
        for name, key, end in message_fields(self.comparison.base):
            found[("field", name, key)].append(end)
        return dict(found)


def _changes(
    source: str, before: Mapping[str, Document], after: Mapping[str, Document]
) -> list[FileChange]:
    removed = {path: item for path, item in before.items() if path not in after}
    added = {path: item for path, item in after.items() if path not in before}
    origins: dict[str, str] = {}
    for digest, (old, new) in _by_digest(removed.items(), added.items()).items():
        if digest and len(old) == len(new) == 1:
            origins[new[0]] = old[0]
    found = [
        FileChange(source, path, "changed")
        for path, item in after.items()
        if path in before and before[path].entry.digest != item.entry.digest
    ]
    found += [
        FileChange(source, path, "moved" if path in origins else "added", origins.get(path, ""))
        for path in added
    ]
    gone = set(origins.values())
    found += [FileChange(source, path, "removed") for path in removed if path not in gone]
    return sorted(found, key=lambda item: item.path)


def _by_digest(
    *sides: Iterable[tuple[str, Document]],
) -> dict[str, tuple[list[str], list[str]]]:
    found: dict[str, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))
    for index, side in enumerate(sides):
        for path, item in side:
            found[item.entry.digest][index].append(path)
    return found


__all__ = ["FileChange", "Impact", "Target"]

"""Loads everything a review needs, with the requester's own accounts.

Repositories must be complete, so any failure there ends the review. Context such as
tickets or telemetry only adds to it, so what cannot be read becomes a reported gap.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..access import Session, named
from ..contracts import Fact, PendingFile, Pin, ReviewRequest, Selection, SourceCoverage
from ..errors import Invalid, NotFound, TooLarge, TurulError
from ..intelligence.analyze import Analyzer, Snapshot, supported
from ..intelligence.isolated import Parsers
from ..intelligence.rules import Comparison
from ..providers.sdk import FactProvider, FactQuery, FileEntry, match_any
from ..workspace import Context, ProfileFile

MAX_FILE = 1_000_000
CACHE_BYTES = 256_000_000
READERS = 12
TICKET = re.compile(r"\b([A-Z][A-Z0-9_]{1,20}-\d{1,8})\b|\bAB#(\d{1,9})\b")


class Contents:
    """Recently read files in memory. Entries belong to one person and one binding."""

    def __init__(self, limit: int = CACHE_BYTES):
        self._limit = limit
        self._size = 0
        self._items: OrderedDict[tuple, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> bytes | None:
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
            return self._items.get(key)

    def put(self, key: tuple, data: bytes) -> None:
        with self._lock:
            if key in self._items or len(data) > self._limit:
                return
            self._items[key] = data
            self._size += len(data)
            while self._size > self._limit:
                self._size -= len(self._items.popitem(last=False)[1])


@dataclass(slots=True)
class Selected:
    """One source with the revisions to compare and their complete listings."""

    name: str
    base: str
    head: str
    title: str = ""
    before: dict[str, FileEntry] = field(default_factory=dict)
    after: dict[str, FileEntry] = field(default_factory=dict)


@dataclass(slots=True)
class Material:
    title: str
    pins: list[Pin]
    contributors: dict[str, str]
    comparison: Comparison
    facts: list[Fact]
    gaps: list[str]
    sources: list[SourceCoverage]
    # Every changed file, including those that cannot be analyzed.
    changes: list[dict]
    excluded: int
    selected: dict[str, Selected]

    def unchanged(self, places: Iterable[tuple[str, str]]) -> list[dict]:
        """Rows for files that did not change but are needed to understand a finding."""
        known = {(row["source"], row["path"]) for row in self.changes}
        found = []
        for source, path in sorted({*places} - known):
            item = self.selected[source]
            if (old := item.before.get(path)) and (new := item.after.get(path)):
                found.append(_row(item, path, "unchanged", old, _place(item.head, new)))
        return found


def validate(context: Context, request: ReviewRequest) -> ProfileFile:
    """Check a request against the workspace before anything is read."""
    profile = context.profiles.get(request.profile)
    if profile is None:
        raise NotFound("no such profile")
    if unknown := sorted(set(request.related) - set(profile.related)):
        raise Invalid(f"'{unknown[0]}' is not a related source of this profile")
    return profile


def pending_digest(files: Iterable[PendingFile]) -> str:
    body = json.dumps(sorted((item.path, item.text) for item in files))
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def mentioned(title: str) -> list[str]:
    """Ticket keys that people put into the title of a change."""
    return list(dict.fromkeys(a or b for a, b in TICKET.findall(title)))


class Collector:
    def __init__(
        self,
        session: Session,
        context: Context,
        owner: str,
        contents: Contents,
        alive: Callable[[], None] = lambda: None,
    ):
        """``alive`` raises when the work should stop."""
        self._session = session
        self._context = context
        self._owner = owner
        self._contents = contents
        self._alive = alive

    def collect(self, request: ReviewRequest) -> Material:
        profile = validate(self._context, request)
        names = [profile.source, *profile.related]
        choices = {profile.source: request.selection, **request.related}
        with ThreadPoolExecutor(READERS, thread_name_prefix="turul-read") as pool:
            selected = list(pool.map(lambda name: self._select(name, choices.get(name)), names))
            wanted = {
                (item.name, entry): revision
                for item in selected
                for revision, listing in ((item.base, item.before), (item.head, item.after))
                for entry in listing.values()
                if self._relevant(profile, entry.path)
            }
            read = dict(pool.map(self._read, wanted.items()))
        facts, gaps, contributors = self.context(
            profile,
            selected[0].title,
            request.tickets,
            {item.name: item.head for item in selected},
            selected[0].head,
        )
        contributors |= {name: self._context.binding(name) for name in names}

        pending = {item.path: item for item in request.pending}
        pins, pairs, coverage, changes = [], {}, [], []
        with Parsers(self._alive) as parsers:
            analyzer = Analyzer(parsers)
            for item in selected:
                self._alive()
                primary = item.name == profile.source
                overlay = pending if primary else {}
                head = item.head + (f"+{pending_digest(request.pending)}" if overlay else "")
                before = self._snapshot(profile, item.name, item.base, item.before, read)
                after = self._snapshot(profile, item.name, item.head, item.after, read)
                after = self._overlay(profile, after, head, overlay)
                analyzed = analyzer.pair(item.name, before, after)
                pairs[item.name] = (analyzed.base, analyzed.head)
                pins.append(
                    Pin(
                        source=item.name,
                        base=item.base,
                        head=head,
                        role="primary" if primary else "related",
                    )
                )
                changes += _changes(item, overlay)
                for side, snapshot, unparsed in (
                    ("base", before, analyzed.unparsed[0]),
                    ("head", after, analyzed.unparsed[1]),
                ):
                    coverage.append(
                        SourceCoverage(
                            source=item.name,
                            side=side,  # type: ignore[arg-type]
                            analyzed=len(snapshot.files) - len(unparsed),
                            unsupported=snapshot.unsupported,
                            unparsed=unparsed,
                            oversized=sorted(snapshot.oversized),
                        )
                    )
        return Material(
            title=selected[0].title,
            pins=pins,
            contributors=contributors,
            comparison=Comparison(profile.source, pairs),
            facts=facts,
            gaps=gaps,
            sources=coverage,
            changes=changes,
            excluded=sum(match_any(change["path"], profile.exclude) for change in changes),
            selected={item.name: item for item in selected},
        )

    # --- repositories -----------------------------------------------------------------

    def _select(self, name: str, choice: Selection | None) -> Selected:
        self._alive()
        try:
            source = self._session.source(name)
            title = ""
            if choice is None:
                base = head = source.resolve(source.default_ref)
            elif choice.change is not None:
                found = source.change(choice.change)
                base, head, title = found.base, found.head, found.title
            else:
                assert choice.head
                base = head = source.resolve(choice.head)
                if choice.base:
                    base = source.common(source.resolve(choice.base), head)
            after = {entry.path: entry for entry in source.files(head)}
            before = after if base == head else {entry.path: entry for entry in source.files(base)}
        except TurulError as error:
            raise named(name, error) from None
        return Selected(name, base, head, title, before, after)

    def _relevant(self, profile: ProfileFile, path: str) -> bool:
        return supported(path) and not match_any(path, profile.exclude)

    def _read(
        self, item: tuple[tuple[str, FileEntry], str]
    ) -> tuple[tuple[str, FileEntry], bytes | None]:
        """The content of one file, or None if it is too large to analyze."""
        (name, entry), revision = item
        self._alive()
        return (name, entry), self.read(name, revision, entry)

    def read(self, name: str, revision: str, entry: FileEntry) -> bytes | None:
        if entry.size is not None and entry.size > MAX_FILE:
            return None
        key = (self._owner, self._context.binding(name), entry.path, entry.digest)
        data = self._contents.get(key)
        if data is None:
            try:
                data = self._session.source(name).read(revision, entry)
            except TooLarge:
                return None
            except TurulError as error:
                raise named(name, error) from None
            self._contents.put(key, data)
        return data if len(data) <= MAX_FILE else None

    def _snapshot(
        self,
        profile: ProfileFile,
        name: str,
        revision: str,
        listing: Mapping[str, FileEntry],
        read: Mapping[tuple[str, FileEntry], bytes | None],
    ) -> Snapshot:
        found = Snapshot(revision, {})
        files: dict[str, bytes] = {}
        for path, entry in listing.items():
            if self._relevant(profile, path):
                data = read[(name, entry)]
                if data is None:
                    found.oversized.append(path)
                else:
                    files[path] = data
            elif not match_any(path, profile.exclude):
                found.unsupported += 1
        found.files = files
        return found

    def _overlay(
        self,
        profile: ProfileFile,
        snapshot: Snapshot,
        revision: str,
        pending: Mapping[str, PendingFile],
    ) -> Snapshot:
        """Put uncommitted files over the committed ones."""
        files = dict(snapshot.files)
        oversized = [path for path in snapshot.oversized if path not in pending]
        for path, item in pending.items():
            files.pop(path, None)
            if item.text is None or not self._relevant(profile, path):
                continue
            data = item.text.encode()
            if len(data) > MAX_FILE:
                oversized.append(path)
            else:
                files[path] = data
        return Snapshot(revision, files, snapshot.unsupported, oversized)

    # --- context ----------------------------------------------------------------------

    def context(
        self,
        profile: ProfileFile,
        title: str,
        tickets: Sequence[str],
        revisions: Mapping[str, str],
        commit: str,
    ) -> tuple[list[Fact], list[str], dict[str, str]]:
        """What the context providers say now: facts, gaps and who supplied something."""
        asked = [key for key in tickets if key]
        extra = [key for key in mentioned(title) if key not in asked]
        claimed: set[str] = set()

        def ask(name: str) -> tuple[list[Fact], list[str]]:
            self._alive()
            facts: list[Fact] = []
            gaps: list[str] = []
            try:
                provider = self._session.provider(name)
            except TurulError as error:
                return [], [named(name, error).message]
            assert isinstance(provider, FactProvider)
            keys = [key for key in (*asked, *extra) if provider.claims(key)]
            claimed.update(keys)
            for key in keys or [None]:
                query = FactQuery((key,) if key else (), revisions, (commit,))
                try:
                    facts += provider.facts(query)
                except TurulError as error:
                    about = f"{key}: " if key else ""
                    gaps.append(about + named(name, error).message)
            return facts, gaps

        with ThreadPoolExecutor(READERS, thread_name_prefix="turul-context") as pool:
            answers = list(pool.map(ask, profile.context))
        gaps = [gap for _, missing in answers for gap in missing]
        gaps += [
            f"{key}: no ticket provider of this profile knows it"
            for key in asked
            if key not in claimed
        ]
        contributors: dict[str, str] = {}
        for name, (facts, _) in zip(profile.context, answers, strict=True):
            if facts:
                contributors[name] = self._context.binding(name)
                backing = getattr(self._context.providers[name].options, "source", None)
                if backing:
                    contributors[backing] = self._context.binding(backing)
        return [fact for facts, _ in answers for fact in facts], gaps, contributors


def _place(revision: str, entry: FileEntry | None) -> dict | None:
    return entry and {"revision": revision, "digest": entry.digest}


def _row(item: Selected, path: str, status: str, old: FileEntry | None, head: dict | None) -> dict:
    return {
        "source": item.name,
        "path": path,
        "status": status,
        "base": _place(item.base, old),
        "head": head,
    }


def _changes(item: Selected, pending: Mapping[str, PendingFile]) -> list[dict]:
    """Which files differ, without their text."""
    found = []
    for path in sorted({*item.before, *item.after, *pending}):
        old, new = item.before.get(path), item.after.get(path)
        head = _place(item.head, new)
        if path in pending:
            head = None if pending[path].text is None else {"pending": True}
        elif old and new and old.digest == new.digest:
            continue
        if old is None and head is None:
            continue
        status = "added" if old is None else "removed" if head is None else "modified"
        found.append(_row(item, path, status, old, head))
    return found


__all__ = ["Collector", "Contents", "Material", "mentioned", "pending_digest", "validate"]

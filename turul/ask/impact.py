"""A change and what it breaks elsewhere, as things that people and models can read.

All words about a problem are fixed or come from the code. No model writes any of them.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from ..contracts import REF, Cell, Fact, Item, Lookup
from ..errors import Invalid
from ..intelligence.compare import Aspect, Change
from ..intelligence.rules import RULES, Atom, Candidate, label
from ..knowledge.impact import FileChange, Impact, Target
from ..knowledge.passages import is_prose

MOST = 8
CHANGED = 200
PROBLEMS = 40
PLACES = 12
SNIPPET = 6
USERS = 4
DIFFS = 20
DIFF = 8_000
# Comparing longer files line by line can take minutes.
LINES = 20_000

_CHANGE = re.compile(
    r"(?:(?:change|pull request|merge request|pr|mr)\s*)?[#!]?([1-9]\d{0,8})", re.I
)
_COMMIT = re.compile(r"commit\s+(\S+)", re.I)
_BRANCH = re.compile(r"(?:branch\s+)?(\S+)", re.I)
_PLACED = re.compile(r"(.+?)\s+in\s+(\S+)", re.I)

ASPECTS: dict[Aspect, str] = {
    "signature": "parameters",
    "type": "type",
    "wire_name": "name in messages",
    "value": "value",
    "behaviour": "behaviour",
    "bases": "base types",
    "visibility": "visibility",
}
TRAITS = {
    "anonymous": "public access",
    "transaction": "a transaction",
    "lock": "a lock",
    "error_handling": "error handling",
    "test": "a test",
}
USES = {
    "call": "calls it",
    "construct": "creates it",
    "read": "reads it",
    "use": "refers to it",
    "subscribe": "receives this message",
    "publish": "publishes this message",
    "request": "sends this request",
    "config": "reads this setting",
    "field": "expects this field",
    "type": "relies on it",
}
KNOWN = (
    "Turul reads the code and knows calls, types, messages, requests, settings, tests and lost "
    "protection. It runs nothing, so this does not prove that the change is safe."
)


@dataclass(frozen=True, slots=True)
class Named:
    """A change in the words of whoever asks."""

    kind: Literal["change", "commit", "branch"]
    value: str
    source: str | None = None


@dataclass(frozen=True, slots=True)
class Chosen:
    """A change that was found."""

    target: Target
    # How it is named from now on. A branch can move, so it is a commit here.
    reference: str
    title: str = ""

    @property
    def whole(self) -> str:
        return f"{self.reference} in {self.target.source}"


def named_changes(text: str) -> list[Named]:
    """The changes that a reference such as ``change 102, commit 1a2b3c4 in ledger`` names."""
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        raise Invalid("say which change to look at, for example change 102 or commit 1a2b3c4")
    if len(parts) > MOST:
        raise Invalid(f"at most {MOST} changes can be looked at together")
    return [_named(part) for part in parts]


def _named(text: str) -> Named:
    source = None
    if placed := _PLACED.fullmatch(text):
        text, source = placed[1].strip(), placed[2]
    if found := _CHANGE.fullmatch(text):
        return Named("change", found[1], source)
    kind: Literal["commit", "branch"] = "commit"
    found = _COMMIT.fullmatch(text)
    if not found:
        kind, found = "branch", _BRANCH.fullmatch(text)
    if not found or not re.fullmatch(REF, found[1]):
        raise Invalid("name a change as change 102, commit 1a2b3c4 or by its branch")
    return Named(kind, found[1], source)


# --- items ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Report:
    items: list[Item]
    cut: bool


class Told:
    """Writes one comparison down."""

    def __init__(
        self,
        impact: Impact,
        chosen: Sequence[Chosen],
        facts: Iterable[Fact] = (),
        base: str = "",
        pending: Collection[str] = (),
    ):
        """``base`` is the revision that somebody asked to compare with. ``pending`` are the
        paths that are not committed."""
        self._impact = impact
        self._chosen = {item.target.source: item for item in chosen}
        self._primary = chosen[0]
        self._pending = pending
        self._found = impact.comparison.candidates(facts)
        self._again = Lookup(
            tool="impact", reference=", ".join(item.whole for item in chosen), revision=base
        )

    def report(self) -> Report:
        diffs, more = self._diffs()
        problems = [self._problem(item) for item in self._found[:PROBLEMS]]
        return Report([self._comparison(), *problems, *diffs], more or len(self._found) > PROBLEMS)

    # --- the change itself --------------------------------------------------------------

    def _comparison(self) -> Item:
        impact = self._impact
        rows, also = self._changes()
        strengths = Counter(item.strength for item in self._found)
        details: dict[str, Cell] = {
            "files": len(impact.files),
            "changes": len(rows),
            "proven": strengths["proven"],
            "indicated": strengths["indicated"],
        }
        title = f"Impact of {self._primary.whole}"
        if self._pending:
            title = f"Impact of uncommitted work on {self._primary.whole}"
        if self._primary.title:
            title += f": {self._primary.title}"
        return Item(
            kind="comparison",
            source=self._primary.target.source,
            title=title,
            place=self._primary.reference,
            details=details,
            text=self._summary(),
            columns=["what", "happened", "place", "used by"],
            rows=rows[:CHANGED],
            cut=len(rows) > CHANGED,
            open=self._again,
            also=[*dict.fromkeys([*self._chosen, *also])],
        )

    def _summary(self) -> str:
        lines = []
        for item in self._chosen.values():
            files = sum(change.source == item.target.source for change in self._impact.files)
            named = f"{item.whole}: {item.title}" if item.title else item.whole
            base, head = item.target.base[:12], item.target.head[:12]
            between = f"from {base} to {head}"
            if item is self._primary and self._pending:
                named += ", with uncommitted work"
                between = (
                    f"on top of {head}" if base == head else f"{between} and what is not in it"
                )
            what = "file" if files == 1 else "files"
            lines.append(f"{named}\n  {between}, {files} {what} changed")
        others = [name for name in self._impact.comparison.pairs if name not in self._chosen]
        if others:
            lines.append(f"Compared with {', '.join(others)} as they are now.")
        else:
            lines.append("There is no other repository to compare it with.")
        if self._found:
            count = len(self._found)
            what = "1 problem was" if count == 1 else f"{count} problems were"
            lines.append(f"{what} found. Each one is listed on its own.")
        else:
            lines.append("Nothing was found that this breaks.")
        return "\n".join([*lines, KNOWN])

    def _changes(self) -> tuple[list[list[Cell]], list[str]]:
        """What is different, and the other repositories that use it."""
        found = []
        also: dict[str, None] = {}
        named: set[tuple[str, str]] = set()
        for source, delta in self._impact.comparison.deltas.items():
            for change in delta.changes:
                named |= {
                    (source, item.path)
                    for item in (change.before, change.after, change.counterpart)
                    if item
                }
                if self._said(change):
                    continue
                users = self._impact.users(change)
                others = [*dict.fromkeys(end.source for end in users if end.source != source)]
                also |= dict.fromkeys(others)
                entity = change.entity
                graph = delta.head if change.after else delta.base
                order = (
                    graph.is_test(entity.key),
                    -len(others),
                    ("removed", "changed", "added").index(change.kind),
                    -len(users),
                    source,
                    entity.path,
                    entity.line,
                )
                shown = [f"{end.name} in {end.source}" for end in users[:USERS]]
                if len(users) > USERS:
                    shown.append(f"{len(users) - USERS} more")
                row: list[Cell] = [
                    label(entity),
                    _happened(change),
                    f"{source}/{entity.path}:{entity.line}",
                    ", ".join(shown),
                ]
                found.append((order, row))
        rows = [row for _, row in sorted(found, key=lambda item: item[0])]
        for file in self._impact.files:
            if (file.source, file.path) not in named or file.problem:
                happened = _file_happened(file)
                rows.append([file.path, happened, f"{file.source}/{file.path}", ""])
        return rows, [*also]

    def _said(self, change: Change) -> bool:
        """Whether another row already says it: the new name of something, or a part of it."""
        if change.kind == "changed":
            return False
        if change.kind == "added" and change.counterpart:
            return True
        delta = self._impact.comparison.deltas[change.source]
        known = delta.by_head if change.kind == "added" else delta.by_base
        whole = known.get(change.entity.container)
        return bool(
            whole
            and whole.kind == change.kind
            and whole.entity.kind in ("type", "function")
            # A new name for a type is a new container for everything in it.
            and not (change.counterpart and not whole.counterpart)
        )

    # --- problems -----------------------------------------------------------------------

    def _problem(self, found: Candidate) -> Item:
        rule = RULES[found.rule]
        said = {name: value or "it" for name, value in found.params.items()}
        text = [rule.explanation.format(**said)]
        if order := self._order(found):
            text.append(order)
        text.append(f"How to check: {rule.verify.format(**said)}")
        text += ["", *self._places(found.atoms[:PLACES])]
        if more := len(found.atoms) - PLACES:
            text += [f"There are {more} more places."] if more > 0 else []
        spot = self._spot(found.atoms)
        return Item(
            kind="impact",
            source=spot.source,
            title=rule.title.format(**said),
            place=spot.path,
            details={
                "rule": found.rule,
                "category": rule.category,
                "severity": found.severity or rule.severity,
                "certainty": found.strength,
            },
            text="\n".join(text),
            open=Lookup(
                tool="open",
                reference=spot.path,
                sources=[spot.source],
                revision=self._revision(spot),
                first=max(1, spot.line - 10),
                last=max(spot.line, spot.end_line) + 30,
            ),
            code=True,
            also=[*dict.fromkeys(atom.source for atom in found.atoms)],
        )

    def _order(self, found: Candidate) -> str:
        """When it happens, if several changes are deployed one after the other."""
        if len(self._chosen) < 2 or not found.rollouts:
            return ""
        if "combined" in found.rollouts:
            return "It still happens when all of these changes are deployed."
        first = self._primary.target.source
        when = {
            "primary-first": f"while only {first} has its change",
            "related-first": f"while only the others have theirs and {first} does not",
        }
        order = " and ".join(when[item] for item in found.rollouts)
        return f"It happens {order}. Once all of them are deployed, it is gone."

    def _places(self, atoms: Sequence[Atom]) -> list[str]:
        found = []
        shown: set[tuple[str, str, int]] = set()
        for atom in atoms:
            where = atom.source
            if atom.source in self._chosen:
                where += ", before the change" if atom.side == "base" else ", after the change"
            found.append(f"{atom.path}:{atom.line} {atom.name} ({where}): {note(atom)}")
            text = self._impact.text(atom.source, atom.side, atom.path)
            spot = (atom.source, atom.path, atom.line)
            if text and (atom.side, *spot) not in shown:
                shown.add((atom.side, *spot))
                lines = text.split("\n")[atom.line - 1 : atom.end_line]
                found += [f"    {line}" for line in lines[:SNIPPET]]
                if len(lines) > SNIPPET:
                    found.append("    [...]")
        return found

    def _spot(self, atoms: Sequence[Atom]) -> Atom:
        """The place that matters most, among those that somebody can open."""
        order = ("dependent", "change", "context", "counterpart")

        def place(atom: Atom) -> tuple:
            return (
                self._uncommitted(atom),
                order.index(atom.role),
                atom.side == "base",
            )

        return min(atoms, key=place)

    def _uncommitted(self, atom: Atom) -> bool:
        mine = atom.source == self._primary.target.source and atom.side == "head"
        return mine and atom.path in self._pending

    def _revision(self, atom: Atom) -> str:
        chosen = self._chosen.get(atom.source)
        if chosen is None:
            return ""
        return chosen.target.base if atom.side == "base" else chosen.target.head

    # --- lines --------------------------------------------------------------------------

    def _diffs(self) -> tuple[list[Item], bool]:
        involved = {(atom.source, atom.path) for item in self._found for atom in item.atoms}
        order = sorted(
            self._impact.files,
            key=lambda file: ((file.source, file.path) not in involved, is_prose(file.path)),
        )
        found = []
        for index, file in enumerate(order):
            if len(found) == DIFFS:
                return found, index < len(order)
            if item := self._diff(file):
                found.append(item)
        return found, False

    def _diff(self, file: FileChange) -> Item | None:
        before = self._impact.text(file.source, "base", file.previous or file.path)
        after = self._impact.text(file.source, "head", file.path)
        # A file without text on one side was too large, or is not text.
        if file.kind == "moved" or (before is None and after is None):
            return None
        if (before is None and file.kind != "added") or (after is None and file.kind != "removed"):
            return None
        text, cut = _difference(before or "", after or "")
        if not text:
            return None
        target = self._chosen[file.source].target
        removed = file.kind == "removed"
        return Item(
            kind="diff",
            source=file.source,
            title=f"{file.path} {_file_happened(file)}",
            place=file.path,
            details={"change": file.kind},
            text=text,
            cut=cut,
            open=Lookup(
                tool="open",
                reference=file.path,
                sources=[file.source],
                revision=target.base if removed else target.head,
            ),
            code=not is_prose(file.path),
        )


def _difference(before: str, after: str) -> tuple[str, bool]:
    """The lines that differ, with those around them, and whether some are left out."""
    old, new = (text.removesuffix("\n").split("\n") if text else [] for text in (before, after))
    if len(old) + len(new) > LINES:
        return f"[too long to compare: {len(old)} lines became {len(new)}]", True
    lines = [*difflib.unified_diff(old, new, lineterm="", n=3)][2:]
    size = 0
    for index, line in enumerate(lines):
        size += len(line) + 1
        if size > DIFF:
            return "\n".join(lines[:index]) or line[:DIFF], True
    return "\n".join(lines), False


def _happened(change: Change) -> str:
    old, new = change.before, change.after or change.counterpart
    if not old or not new:
        return change.kind
    if change.kind == "removed":
        parts = []
        if new.name != old.name:
            parts.append(f"renamed to {label(new)}")
        if new.path != old.path:
            parts.append(f"moved to {new.path}")
        return " and ".join(parts) or f"replaced by {label(new)}"
    names = ASPECTS | {"behaviour": "contents"} if new.kind == "type" else ASPECTS
    known = [names[item] for item in get_args(Aspect) if item in change.aspects - {"traits"}]
    known += [f"without {TRAITS.get(item, item)}" for item in sorted(old.traits - new.traits)]
    known += [f"with {TRAITS.get(item, item)}" for item in sorted(new.traits - old.traits)]
    return f"changed: {', '.join(known)}"


def _file_happened(file: FileChange) -> str:
    happened = f"moved from {file.previous}" if file.kind == "moved" else file.kind
    return f"{happened}, but it {file.problem}" if file.problem else happened


def note(atom: Atom) -> str:
    """What a place has to do with a problem."""
    if atom.role == "change":
        if atom.kind == "config":
            return "new required setting"
        if atom.change in ("added", "removed"):
            return f"{atom.change} by this change"
        return "before this change" if atom.side == "base" else "after this change"
    if atom.role == "dependent":
        return USES.get(atom.kind, "relies on it")
    if atom.role == "counterpart":
        return USES["publish"] if atom.kind == "publish" else "what it relies on"
    if atom.kind == "endpoint":
        return "the endpoint"
    if atom.kind in USES and atom.kind not in ("field", "type"):
        return {"call": "called here", "read": "read here"}.get(atom.kind, "referred to here")
    return "related"


__all__ = ["Chosen", "Named", "Report", "Told", "named_changes", "note"]

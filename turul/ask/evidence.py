"""What was found for one question, and how a model gets to see it.

Everything a model reads goes through here: raw things come in, and only pieces that the
tokenizer cleared go out. Each thing has an id, such as ``e3``, that a statement can cite and
a lookup can open.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from ..contracts import Cell, Citation, Detail, Found, Item, Lookup, Shown, Told
from ..errors import Invalid, PrivacyViolation
from ..privacy import Cleared, Person, Shield, Style
from ..privacy.shield import TOKEN
from ..providers.sdk import iso
from .desk import LOGGED

ALIAS = re.compile(r"e[1-9]\d{0,4}")
# Clearing one text can reveal a name that is in another. More rounds than this are a mistake.
ROUNDS = 10
# Characters of one thing. Only tables get longer than what the desk already cuts.
LARGEST = 60_000
# A longer file is opened around the place that was found.
LONG_FILE = 400
BEFORE = 40
# One part in this many is kept for the titles of what has no room.
TITLES = 10
# A text is not cut any shorter than this to make it fit.
SMALLEST = 200
# What is a part of a file.
FILES = ("file", "relationship", "impact", "diff")


class Clearing:
    """Clears many texts that belong together, and each of them only once if possible."""

    def __init__(self, shield: Shield):
        self._shield = shield
        self._done: dict[tuple[str, ...], tuple[int, Cleared]] = {}

    def forget(self) -> None:
        """Clear every text again when it is needed. What was learned stays."""
        self._done.clear()

    def text(self, value: str, style: Style = "text") -> Cleared:
        return self._get(("", style, value), lambda: self._shield.clear(value, style))

    def code(self, value: str) -> Cleared:
        return self.text(value, "code")

    def field(self, name: str, value: Cell) -> Cleared | Cell:
        """A named value. A number stays one, unless its name says that it is about somebody."""
        if value is None or isinstance(value, bool):
            return value
        cleared = self._get(
            (name, type(value).__name__, str(value)), lambda: self._shield.field(name, value)
        )
        return cleared if isinstance(value, str) or cleared.replaced else value

    def problem(self, gap: str, names: Collection[str]) -> tuple[str, Cleared]:
        """What went wrong, and in which of these sources.

        The name of a source stands alone. Otherwise it looks like the label of a value.
        """
        name, _, rest = gap.partition(": ")
        return (name, self.text(rest)) if rest and name in names else ("", self.text(gap))

    def _get(self, key: tuple[str, ...], clear: Callable[[], Cleared]) -> Cleared:
        since, cleared = self._done.get(key, (0, None))
        if cleared is None or self._shield.stale(cleared, since):
            cleared = clear()
        self._done[key] = (self._shield.known, cleared)
        return cleared

    def settle[T](self, build: Callable[[], T]) -> T:
        """Build something again until no part of it revealed a name that others may have."""
        for _ in range(ROUNDS):
            known = self._shield.known
            built = build()
            if self._shield.known == known:
                return built
        raise PrivacyViolation("the evidence could not be cleared of personal data")


@dataclass
class Piece:
    id: str
    item: Item
    # The request that first had it, and the last one for which it was found.
    step: int
    used: int
    # How well it fits, where 0 is the best of its step.
    rank: int
    # What a model was told about it, once it was.
    shown: Shown | None = None


@dataclass
class Seen:
    """The evidence of one request."""

    views: list[dict[str, Any]] = field(default_factory=list)
    # Only these had their content, so only these can be cited.
    full: dict[str, dict[str, Any]] = field(default_factory=dict)


class Evidence:
    def __init__(self, shield: Shield, clearing: Clearing):
        self._shield = shield
        self._clear = clearing
        self._pieces: dict[str, Piece] = {}
        self._known: dict[bytes, str] = {}
        self._given = 0

    def add(self, found: Iterable[Found], step: int) -> list[list[str]]:
        """Keep what was found for a request. Returns the ids for each of the lookups."""
        found = [*found]
        self._shield.learn(
            Person(party.name, tuple(party.aliases))
            for answer in found
            for item in answer.items
            for party in item.people
        )
        rank = 0
        ids = []
        for answer in found:
            own = []
            for item in answer.items:
                name = self._name(item)
                piece = self._pieces.setdefault(name, Piece(name, item, step, step, rank))
                if piece.used < step:
                    piece.used, piece.rank = step, rank
                rank += 1
                own.append(name)
            ids.append([*dict.fromkeys(own)])
        return ids

    def again(self, names: Iterable[str], step: int) -> None:
        """Something that was found before is wanted for this request as well."""
        for rank, name in enumerate(names):
            self._pieces[name].used, self._pieces[name].rank = step, rank

    def _name(self, item: Item) -> str:
        key = _identity(item)
        if key not in self._known:
            self._given += 1
            self._known[key] = f"e{self._given}"
        return self._known[key]

    def keep(self, most: int) -> None:
        """Forget what was not needed for longest, down to this many characters.

        An id that was given once never means anything else.
        """
        sizes = {name: len(piece.item.model_dump_json()) for name, piece in self._pieces.items()}
        total = sum(sizes.values())
        if total <= most:
            return
        for piece in sorted(self._pieces.values(), key=lambda piece: (piece.used, -piece.rank)):
            if total <= most // 2:
                break
            total -= sizes[piece.id]
            del self._pieces[piece.id]
        self._known = {key: name for key, name in self._known.items() if name in self._pieces}
        self._clear.forget()

    def item(self, name: str) -> Item:
        return self._pieces[name].item

    def called(self, reference: str) -> str:
        """What people call this. It is only something else for the id of a piece."""
        piece = self._pieces.get(reference.strip())
        return (piece.item.place or piece.item.title) if piece else reference

    # --- opening ------------------------------------------------------------------------

    def order(self, lookup: Lookup) -> Lookup:
        """A lookup with tokens and ids, as one that the desk understands."""
        resolve = self._shield.resolve
        filters = [
            item.model_copy(update={"value": resolve(item.value)}) for item in lookup.filters
        ]
        names = ("about", "reference", "revision", "table")
        values = {name: resolve(getattr(lookup, name)) for name in names}
        resolved = lookup.model_copy(update={**values, "filters": filters})
        if unknown := TOKEN.search(resolved.model_dump_json()):
            raise Invalid(f"nobody knows what {unknown[0]} stands for, so it cannot be looked up")
        return self._locate(resolved)

    def _locate(self, lookup: Lookup) -> Lookup:
        name = lookup.reference.strip()
        if lookup.tool not in ("open", "impact", "history") or not ALIAS.fullmatch(name):
            return lookup
        piece = self._pieces.get(name)
        if piece is None:
            raise Invalid(f"there is no evidence {name}")
        spot = piece.item.open
        if lookup.tool == "history":
            if piece.item.kind not in FILES:
                raise Invalid(f"{name} is not a file, so it has no history")
            changes = {"reference": spot.reference, "sources": spot.sources}
            return lookup.model_copy(update=changes)
        if lookup.tool == "impact":
            if spot.tool == "impact":
                return spot.model_copy(update={"revision": lookup.revision or spot.revision})
            if not spot.reference.startswith(("change ", "commit ")):
                raise Invalid(f"{name} is not a change, so there is nothing to compare")
            changed = {"reference": spot.reference, "sources": spot.sources}
            return lookup.model_copy(update=changed)
        if spot.tool != "open":
            return spot.model_copy(update={"about": lookup.about}) if lookup.about else spot
        first, last = lookup.first, lookup.last
        long = piece.item.kind in FILES and piece.item.total > LONG_FILE
        if long and not (first or last or lookup.about):
            first = max(1, piece.item.first - BEFORE)
        elif piece.item.kind == "impact" and not (first or last or lookup.about):
            first = spot.first
        return spot.model_copy(
            update={
                "first": first,
                "last": last,
                "about": lookup.about,
                "revision": lookup.revision or spot.revision,
            }
        )

    # --- showing ------------------------------------------------------------------------

    def clear(self) -> None:
        """Make sure that everything that is in here has its tokens."""
        for piece in self._pieces.values():
            self._view(piece, LARGEST)

    def fit(self, room: int) -> Seen:
        """As much as fits. What was not needed lately goes first, then what fits least."""
        order = sorted(self._pieces.values(), key=lambda piece: (piece.used, -piece.rank))
        views = {name: self._view(piece, room // 3) for name, piece in self._pieces.items()}
        sizes = {name: self._size(view) for name, view in views.items()}
        total = sum(sizes.values())
        short = set()
        for piece in order:
            if total <= room:
                break
            views[piece.id] = self._stub(views[piece.id])
            total += self._size(views[piece.id]) - sizes[piece.id]
            sizes[piece.id] = self._size(views[piece.id])
            short.add(piece.id)
        for piece in order:
            if total <= room:
                break
            total -= sizes[piece.id]
            del views[piece.id]
        return Seen(
            [*views.values()], {name: view for name, view in views.items() if name not in short}
        )

    def best(self, room: int, names: Sequence[str]) -> Seen:
        """As much of these as fits, where the best is first. The rest gets only its title."""
        most = room // min(3, max(1, len(names)))
        views = {name: self._view(self._pieces[name], most) for name in names}
        full, stubs = {}, {}
        titles = room // TITLES if len(names) > 1 else 0
        left = room - titles
        for name, view in views.items():
            if not full:
                view = self._shorter(self._pieces[name], view, most, left)
            if (size := self._size(view)) <= left:
                full[name] = view
                left -= size
        left += titles
        for name, view in views.items():
            if name not in full and (size := self._size(self._stub(view))) <= left:
                stubs[name] = self._stub(view)
                left -= size
        return Seen([*full.values(), *stubs.values()], full)

    def _shorter(self, piece: Piece, view: dict[str, Any], most: int, room: int) -> dict[str, Any]:
        """As much of one thing as fits. How long it gets when it is written is not known before."""
        while (size := self._size(view)) > room and most > SMALLEST:
            most = max(SMALLEST, min(most * room // size, most * 9 // 10))
            view = self._view(piece, most)
        return view

    def told(self, seen: Seen) -> None:
        """A model was given this now."""
        for name, view in seen.full.items():
            spot = self._as_asked(self._pieces[name].item)
            self._pieces[name].shown = Shown(**_told(view), open=spot)

    @property
    def shown(self) -> list[Shown]:
        return [piece.shown for piece in self._pieces.values() if piece.shown]

    def sources(self) -> set[str]:
        """Every source that something here is from."""
        return {
            name
            for piece in self._pieces.values()
            for name in (piece.item.source, *piece.item.also)
        }

    def _size(self, view: Mapping[str, Any]) -> int:
        return len(self._shield.seal(view).text) + 1

    def _view(self, piece: Piece, most: int) -> dict[str, Any]:
        item, clear = piece.item, self._clear
        style: Style = "code" if item.code else "text"
        text, first, last = self._part(item, clear.text(item.text, style), most)
        view = {
            "id": piece.id,
            "step": piece.step,
            "kind": clear.code(item.kind),
            "source": item.source,
            "title": clear.text(item.title, style),
            "place": clear.text(item.place, style),
            "at": clear.code(iso(item.at)) if item.at else None,
            "details": [
                {"name": clear.code(name), "value": clear.field(name, value)}
                for name, value in item.details.items()
            ],
            "text": text if item.text else None,
            "first": first,
            "last": last,
            "total": item.total,
            "columns": [clear.code(name) for name in item.columns],
        }
        rows, cut = self._rows(item, min(LARGEST, most) - self._size(view))
        cut = cut or len(text.text) < len(clear.text(item.text, style).text)
        view |= {"rows": rows, "cut": item.cut or cut}
        # Nothing is said about what a thing does not have.
        return {name: value for name, value in view.items() if value or name == "id"}

    @staticmethod
    def _part(item: Item, text: Cleared, most: int) -> tuple[Cleared, int, int]:
        """As many whole lines as there is room for, and which ones. Of a log it is the end."""
        if len(text.text) <= most:
            return text, item.first, item.last
        lines = text.text.split("\n")
        tail = item.kind in LOGGED
        count = size = 0
        for line in reversed(lines) if tail else lines:
            size += len(line) + 1
            if size > most and count:
                break
            count += 1
        start = len(lines) - count if tail else 0
        # Parts of a file say themselves which lines they are.
        whole = item.last - item.first + 1 == len(lines)
        first = item.first + start if whole else item.first
        last = first + count - 1 if whole else item.last
        return text.lines(start + 1, start + count).cut(most), first, last

    def _rows(self, item: Item, room: int) -> tuple[list[list[Any]], bool]:
        rows: list[list[Any]] = []
        for raw in item.rows:
            row = [
                self._clear.field(name, value)
                for name, value in zip(item.columns, raw, strict=True)
            ]
            room -= len(self._shield.seal({"row": row}).text)
            if room < 0:
                return rows, True
            rows.append(row)
        return rows, False

    @staticmethod
    def _stub(view: Mapping[str, Any]) -> dict[str, Any]:
        kept = ("id", "step", "kind", "source", "title", "place", "at")
        return {name: view[name] for name in kept if name in view} | {"left_out": True}

    def _as_asked(self, item: Item) -> Lookup:
        """How it is opened again. What people or models wrote in there is cleared."""
        spot = item.open
        if spot.tool == "open":
            return spot
        filters = [
            each.model_copy(update={"value": self._clear.text(each.value).text})
            for each in spot.filters
        ]
        return spot.model_copy(
            update={"about": self._clear.text(spot.about).text, "filters": filters}
        )


def _identity(item: Item) -> bytes:
    parts = item.source, item.kind, item.place, item.title, item.first, item.last, item.text
    return sha256(json.dumps([*parts, item.rows], default=str).encode()).digest()


def _plain(value: Any) -> Any:
    return value.text if isinstance(value, Cleared) else value


def _told(view: Mapping[str, Any]) -> dict[str, Any]:
    at = _plain(view.get("at"))
    return {
        "id": view["id"],
        "kind": _plain(view["kind"]),
        "source": view["source"],
        "title": _plain(view.get("title", "")),
        "place": _plain(view.get("place", "")),
        "at": datetime.fromisoformat(at).astimezone(UTC) if at else None,
        "step": view["step"],
        "details": [
            Detail(name=_plain(item["name"]), value=_plain(item["value"]))
            for item in view.get("details", [])
        ],
        "text": _plain(view.get("text", "")),
        "first": view.get("first", 0),
        "last": view.get("last", 0),
        "total": view.get("total", 0),
        "columns": [_plain(name) for name in view.get("columns", [])],
        "rows": [[_plain(value) for value in row] for row in view.get("rows", [])],
        "cut": view.get("cut", False),
    }


def told(view: Mapping[str, Any]) -> Told:
    """A view as a coding agent gets it. It does not say how the original is opened."""
    return Told(**_told(view))


def citation(shown: Told) -> Citation:
    return Citation(**{name: getattr(shown, name) for name in Citation.model_fields})


__all__ = ["ALIAS", "Clearing", "Evidence", "Seen", "citation", "told"]

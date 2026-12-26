"""What was found for one question, and how a model gets to see it.

Everything a model reads goes through here: raw things come in, and only pieces that the
tokenizer cleared go out. Each thing has an id, such as ``e3``, that a statement can cite and
a lookup can open.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..contracts import Cell, Citation, Detail, Found, Item, Lookup, Shown
from ..errors import Invalid, PrivacyViolation
from ..privacy import Cleared, Person, Shield, Style
from ..providers.sdk import iso

ALIAS = re.compile(r"e[1-9]\d{0,4}")
# Clearing one text can reveal a name that is in another. More rounds than this are a mistake.
ROUNDS = 10
# Characters of one thing. Only tables get longer than what the desk already cuts.
LARGEST = 60_000
# A longer file is opened around the place that was found.
LONG_FILE = 400
BEFORE = 40
# What is a part of a file.
FILES = ("file", "relationship")


class Clearing:
    """Clears many texts that belong together, and each of them only once if possible."""

    def __init__(self, shield: Shield):
        self._shield = shield
        self._done: dict[tuple[str, ...], tuple[int, Cleared]] = {}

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
        self._known: dict[tuple[Any, ...], str] = {}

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
                key = _identity(item)
                name = self._known.setdefault(key, f"e{len(self._known) + 1}")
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

    # --- opening ------------------------------------------------------------------------

    def locate(self, lookup: Lookup) -> Lookup:
        """A lookup that names evidence by its id, as one that the desk understands."""
        name = lookup.reference.strip()
        if lookup.tool not in ("open", "history") or not ALIAS.fullmatch(name):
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
        if spot.tool != "open":
            return spot.model_copy(update={"about": lookup.about}) if lookup.about else spot
        first, last = lookup.first, lookup.last
        long = piece.item.kind in FILES and piece.item.total > LONG_FILE
        if long and not (first or last or lookup.about):
            first = max(1, piece.item.first - BEFORE)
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
        views = {name: self._view(piece, room // 3) for name, piece in self._pieces.items()}
        sizes = {name: self._size(view) for name, view in views.items()}
        total = sum(sizes.values())
        order = sorted(self._pieces.values(), key=lambda piece: (piece.used, -piece.rank))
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

    def told(self, seen: Seen) -> None:
        """A model was given this now."""
        for name, view in seen.full.items():
            self._pieces[name].shown = _shown(view, self._as_asked(self._pieces[name].item))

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
            "text": clear.text(item.text, style) if item.text else None,
            "first": item.first,
            "last": item.last,
            "total": item.total,
            "columns": [clear.code(name) for name in item.columns],
        }
        rows, cut = self._rows(item, min(LARGEST, most) - self._size(view))
        view |= {"rows": rows, "cut": item.cut or cut}
        # Nothing is said about what a thing does not have.
        return {name: value for name, value in view.items() if value or name == "id"}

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


def _identity(item: Item) -> tuple[Any, ...]:
    rows = json.dumps(item.rows, default=str) if item.rows else ""
    return (item.source, item.kind, item.place, item.title, item.first, item.last, item.text, rows)


def _plain(value: Any) -> Any:
    return value.text if isinstance(value, Cleared) else value


def _shown(view: Mapping[str, Any], spot: Lookup) -> Shown:
    at = _plain(view.get("at"))
    return Shown(
        id=view["id"],
        kind=_plain(view["kind"]),
        source=view["source"],
        title=_plain(view.get("title", "")),
        place=_plain(view.get("place", "")),
        at=datetime.fromisoformat(at).astimezone(UTC) if at else None,
        step=view["step"],
        details=[
            Detail(name=_plain(item["name"]), value=_plain(item["value"]))
            for item in view.get("details", [])
        ],
        text=_plain(view.get("text", "")),
        first=view.get("first", 0),
        last=view.get("last", 0),
        total=view.get("total", 0),
        columns=[_plain(name) for name in view.get("columns", [])],
        rows=[[_plain(value) for value in row] for row in view.get("rows", [])],
        cut=view.get("cut", False),
        open=spot,
    )


def citation(shown: Shown) -> Citation:
    return Citation(**{name: getattr(shown, name) for name in Citation.model_fields})


__all__ = ["ALIAS", "Clearing", "Evidence", "Seen", "citation"]

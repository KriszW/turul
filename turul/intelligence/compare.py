"""What changed between two revisions of one source, by entity instead of by line."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from .graph import SourceGraph
from .model import Entity, Expr, Text

ChangeKind = Literal["added", "removed", "changed"]
Aspect = Literal[
    "signature", "type", "wire_name", "value", "behaviour", "bases", "traits", "visibility"
]
# Suffixes that only tell duplicates apart, so they may shift between revisions.
DUPLICATE = re.compile(r"(#\d+|@[^:]+)(?=\.|$)")


@dataclass(slots=True)
class Change:
    source: str
    kind: ChangeKind
    before: Entity | None
    after: Entity | None
    aspects: set[Aspect] = field(default_factory=set)
    # The likely replacement of a removed entity, or the original of an added one.
    counterpart: Entity | None = None

    @property
    def entity(self) -> Entity:
        found = self.after or self.before
        assert found
        return found


def signature(entity: Entity) -> tuple:
    return tuple(
        (item.type, item.required, item.variadic, item.keyword_only)
        for item in entity.parameters or []
    )


def _stable(key: str) -> str:
    return DUPLICATE.sub("", key)


def renamed(expr: Expr | None, names: dict[str, str]) -> Expr | None:
    """An expression from before the change, written with the names used after it."""
    match expr:
        case ("name", str(name)):
            return ("name", names.get(name, name))
        case ("member", ("self",) as owner, str(name)):
            return ("member", owner, names.get(name, name))
        case (("member" | "result" | "parameter" | "box") as kind, inner, *rest):
            return (kind, renamed(inner, names), *rest)
    return expr


def renamed_text(text: Text | None, names: dict[str, str]) -> Text | None:
    if text is None:
        return None
    return tuple(part if isinstance(part, str) else renamed(part, names) for part in text)


class Delta:
    """The entity-level difference of one source."""

    def __init__(self, base: SourceGraph, head: SourceGraph):
        self.source = head.source
        self.base = base
        self.head = head
        self.changes: list[Change] = []
        # Base key -> head entity for everything that survived.
        self.survivors: dict[str, Entity] = {}
        self.by_base: dict[str, Change] = {}
        self.by_head: dict[str, Change] = {}
        # Base container -> old name -> new name of its renamed fields and variables.
        self._names: dict[str, dict[str, str]] = defaultdict(dict)
        if base is not head:
            self._compare()

    def _compare(self) -> None:
        groups: dict[tuple, tuple[list[Entity], list[Entity]]] = defaultdict(lambda: ([], []))
        for index, graph in enumerate((self.base, self.head)):
            for entity in graph.entities.values():
                identity = (entity.kind, _stable(entity.container), _stable(entity.key))
                groups[identity][index].append(entity)
        removed: list[Entity] = []
        added: list[Entity] = []
        for before, after in groups.values():
            left, right = self._pair(before, after)
            removed += left
            added += right
        self._replacements(removed, added)

    def _pair(self, before: list[Entity], after: list[Entity]) -> tuple[list[Entity], list[Entity]]:
        """Pair overloads by the strictest criterion that still matches."""
        for same in (
            lambda a, b: signature(a) == signature(b) and a.body == b.body and a.path == b.path,
            lambda a, b: signature(a) == signature(b),
            lambda a, b: True,
        ):
            for old in list(before):
                new = next((item for item in after if same(old, item)), None)
                if new:
                    before.remove(old)
                    after.remove(new)
                    self._survived(old, new)
        return before, after

    def _survived(self, old: Entity, new: Entity) -> None:
        self.survivors[old.key] = new
        aspects: set[Aspect] = set()
        if signature(old) != signature(new):
            aspects.add("signature")
        if (old.type, old.value_class) != (new.type, new.value_class):
            aspects.add("type")
        if old.wire != new.wire:
            aspects.add("wire_name")
        if old.value != new.value:
            aspects.add("value")
        if set(old.bases) != set(new.bases):
            aspects.add("bases")
        if old.traits != new.traits:
            aspects.add("traits")
        if old.public != new.public:
            aspects.add("visibility")
        if old.body != new.body:
            aspects.add("behaviour")
        if aspects:
            self._record(Change(self.source, "changed", old, new, aspects))

    def _replacements(self, removed: list[Entity], added: list[Entity]) -> None:
        taken: set[str] = set()
        for old in removed:
            new = self._replacement(old, removed, [item for item in added if item.key not in taken])
            if new:
                taken.add(new.key)
            change = Change(self.source, "removed", old, None, counterpart=new)
            if not self._empty_module(old):
                self._record(change)
        for change in self.changes:
            old, new = change.before, change.counterpart
            # Without a known type this could be another dependency under another name.
            if change.kind == "removed" and old and new and old.kind in ("field", "variable"):
                if old.type is not None and old.type == new.type:
                    self._names[old.container][old.name] = new.name
        origins = {
            change.counterpart.key: change.before
            for change in self.changes
            if change.kind == "removed" and change.counterpart
        }
        for new in added:
            if not self._empty_module(new):
                self._record(
                    Change(self.source, "added", None, new, counterpart=origins.get(new.key))
                )

    @staticmethod
    def _empty_module(entity: Entity) -> bool:
        """A file whose only content is its declarations adds no fact of its own."""
        return entity.kind == "module"

    @staticmethod
    def _replacement(old: Entity, removed: list[Entity], added: list[Entity]) -> Entity | None:
        def alike(item: Entity) -> bool:
            return item.kind == old.kind and item.language == old.language

        def place(item: Entity) -> str:
            return re.split(r"::|[./]", _stable(item.container))[-1]

        # The same declaration in another place.
        moved = [
            item
            for item in added
            if alike(item)
            and item.name == old.name
            and (item.body == old.body or place(item) == place(old))
        ]
        if len(moved) == 1:
            return moved[0]

        def sibling(item: Entity) -> bool:
            return (
                alike(item)
                and _stable(item.container) == _stable(old.container)
                and signature(item) == signature(old)
                and item.value_class == old.value_class
                and item.path == old.path
            )

        # One declaration gone and one new, of the same shape and in the same place.
        candidates = [item for item in added if sibling(item)]
        rivals = [item for item in removed if sibling(item)]
        return candidates[0] if len(candidates) == 1 and len(rivals) == 1 else None

    def _record(self, change: Change) -> None:
        self.changes.append(change)
        if change.before:
            self.by_base[change.before.key] = change
        if change.after:
            self.by_head[change.after.key] = change

    def head_of(self, base_key: str) -> Entity | None:
        """Where a base entity lives now: unchanged, moved or renamed."""
        if self.base is self.head:
            return self.head.entities.get(base_key)
        if base_key in self.survivors:
            return self.survivors[base_key]
        change = self.by_base.get(base_key)
        return change.counterpart if change else None

    def names(self, old: Entity, new: Entity) -> dict[str, str]:
        """Old name -> new name of what a function can see and only got another name."""
        scopes, key = [], old.container
        while key and len(scopes) < 12:
            scopes.append(self._names.get(key, {}))
            entity = self.base.entities.get(key)
            key = entity.container if entity else ""
        found: dict[str, str] = {}
        for scope in reversed(scopes):
            found |= scope
        before, after = old.parameters or [], new.parameters or []
        for index, item in enumerate(before):
            other = after[index] if len(before) == len(after) else item
            same = item.type is not None and item.type == other.type
            found[item.name] = other.name if same else item.name
        return found

    def touching(self, key: str, side: Literal["base", "head"]) -> Change | None:
        """The change to an entity or to the nearest declaration that encloses it."""
        index, graph = (self.by_base, self.base) if side == "base" else (self.by_head, self.head)
        for _ in range(12):
            if key in index:
                return index[key]
            entity = graph.entities.get(key)
            if entity is None or not entity.container:
                return None
            key = entity.container
        return None

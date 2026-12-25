"""Turns a comparison into numbered facts, and groups them into dossiers for models.

The notebook owns both directions of the mapping: what a model is told about an
entity, and where a person finds it. Only the first half can leave the process.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, get_args

from ..contracts import Category, Fact
from ..intelligence.compare import Change, renamed, renamed_text, signature
from ..intelligence.conventions import plain
from ..intelligence.graph import Resolution, Site, World
from ..intelligence.model import Entity, Reference
from ..intelligence.rules import RULES, Atom, Candidate, Comparison, Side
from ..privacy import Aliases, Dossier, Sealed, seal
from ..privacy.dossier import (
    AnyFact,
    CandidateItem,
    EntityFact,
    HypothesisItem,
    LinkFact,
    SettingFact,
    SignalFact,
    SourceFact,
    TopicFact,
    Trait,
    ValueClass,
)

TRAITS = frozenset(get_args(Trait))
VALUES = frozenset(get_args(ValueClass))
FOCUSES: tuple[Category, ...] = get_args(Category)
LINKS = {"call", "construct", "read", "use", "publish", "subscribe", "request"}
SIGNALS_FOR = {"deployment", "reliability", "tests"}
MAX_CALLERS = 20
MAX_LINKS = 60
MAX_FACTS = 400
MAX_WIDER = 200


@dataclass(slots=True)
class Link:
    reference: Reference
    resolution: Resolution
    side: Side
    change: str


@dataclass(slots=True)
class Group:
    """Facts that belong together, so they are never split over two dossiers."""

    facts: list[str] = field(default_factory=list)
    candidate: str | None = None


class Notebook:
    def __init__(self, comparison: Comparison, context: Iterable[Fact] = ()):
        self.comparison = comparison
        self.context = list(context)
        self.aliases = Aliases()
        self.facts: dict[str, AnyFact] = {}
        # Where a person finds each fact. Signals have no location.
        self.atoms: dict[str, Atom] = {}
        self.candidates: dict[str, Candidate] = {}
        self.candidate_facts: dict[str, list[str]] = {}
        self._tested: dict[str, set[str]] = {}
        self._sites: dict[tuple[str, Side], dict[tuple, Reference]] = {}
        self._handlers: dict[int, set[tuple[str, str]]] = {}

    # --- facts --------------------------------------------------------------------

    def _world(self, side: Side) -> World:
        return self.comparison.base if side == "base" else self.comparison.head

    def source(self, name: str) -> str:
        return self.aliases.issue("s", name)

    def name(self, text: str) -> str:
        """Equal names get equal aliases, whatever casing each language prefers."""
        return self.aliases.issue("m", plain(text) or text)

    def sources(self) -> list[SourceFact]:
        return [
            SourceFact(
                id=self.source(name),
                role="primary" if name == self.comparison.primary else "related",
                changed=bool(delta.changes),
            )
            for name, delta in self.comparison.deltas.items()
        ]

    def entity(self, source: str, side: Side, key: str) -> str | None:
        delta = self.comparison.deltas[source]
        if delta.base is delta.head:
            side = "head"
        elif side == "base" and key not in delta.by_base:
            # Unchanged entities are described once.
            survivor = delta.survivors.get(key)
            if survivor:
                side, key = "head", survivor.key
        graph = self._world(side).graphs[source]
        entity = graph.entities.get(key)
        if entity is None:
            return None
        alias = self.aliases.issue("f", ("entity", source, side, key))
        if alias in self.facts:
            return alias
        self.atoms[alias] = self.comparison.entity_atom("context", side, source, entity)
        change = (delta.by_base if side == "base" else delta.by_head).get(key)
        values: dict[str, Any] = {}
        if change:
            values = self._changed(change, side)
        container = graph.entities.get(entity.container)
        if container and container.kind != "module":
            values["within"] = self.entity(source, side, container.key)
        if entity.parameters is not None:
            values["parameters"] = len(entity.parameters)
            values["required"] = sum(item.required for item in entity.parameters)
        if entity.kind == "endpoint":
            state = self.comparison.authorized(self._world(side), source, entity)
            values["protection"] = {
                True: "required",
                False: "none_visible",
                None: "explicitly_public",
            }[state]
        test = graph.is_test(key)
        if entity.kind == "function" and side == "head" and change and not test:
            values["reached_by_tests"] = key in self._reached(source)
        fact = EntityFact(
            type="entity",
            id=alias,
            source=self.source(source),
            side=side,
            kind=entity.kind,
            language=entity.language,  # type: ignore[arg-type]
            name=self.name(entity.wire or entity.name),
            change=change.kind if change else "unchanged",
            traits=sorted(entity.traits & TRAITS),  # type: ignore[arg-type]
            public=entity.public,
            test=test,
            value=entity.value_class if entity.value_class in VALUES else None,  # type: ignore[arg-type]
            optional=entity.optional,
            callers=min(len(self._world(side).callers.get((source, key), [])), 10_000),
            **values,
        )
        self.facts[alias] = fact
        if change and side == "head" and (other := change.before or change.counterpart):
            fact = fact.model_copy(update={"other_side": self.entity(source, "base", other.key)})
        elif change and side == "base" and (other := change.after or change.counterpart):
            fact = fact.model_copy(update={"other_side": self.entity(source, "head", other.key)})
        self.facts[alias] = fact
        return alias

    @staticmethod
    def _changed(change: Change, side: Side) -> dict[str, Any]:
        old = change.before or change.counterpart
        new = change.after or change.counterpart
        if side == "base" or not old or not new:
            return {}
        aspects = set(change.aspects)
        if change.kind == "added":
            aspects = {"behaviour"} if old.body != new.body else set()
            if signature(old) != signature(new):
                aspects.add("signature")
        return {
            "aspects": sorted(aspects),
            "lost": sorted((old.traits - new.traits) & TRAITS),
            "gained": sorted((new.traits - old.traits) & TRAITS),
        }

    def _reached(self, source: str) -> set[str]:
        if source not in self._tested:
            graph = self.comparison.head.graphs[source]
            tests = [key for key, item in graph.entities.items() if "test" in item.traits]
            self._tested[source] = self.comparison.reach(self.comparison.head, source, tests)
        return self._tested[source]

    def link(self, source: str, link: Link) -> str | None:
        reference, resolution, side = link.reference, link.resolution, link.side
        if reference.kind == "config":
            return self.setting(source, reference)
        world = self._world(side)
        origin = self.entity(source, side, reference.origin)
        if origin is None:
            return None
        identity = (reference.path, reference.line, reference.kind, reference.name)
        alias = self.aliases.issue("f", ("link", source, side, *identity))
        if alias in self.facts:
            return alias
        target, status = None, resolution.status
        quality: str = resolution.quality if status == "resolved" else status
        if status == "resolved":
            target = self.entity(resolution.source, side, resolution.targets[0])
        elif status == "missing" and resolution.within:
            target = self.entity(resolution.source, side, resolution.within)
        elif reference.kind == "request":
            path = next(
                (path for site, path in world.requests if site.reference is reference), None
            )
            serving = world.serving(reference.method or "ANY", path) if path else []
            if serving:
                target, quality = self.entity(serving[0][0], side, serving[0][1].key), "inferred"
        self.atoms[alias] = self.comparison.site_atom("context", world, Site(source, reference))
        self.facts[alias] = LinkFact(
            type="link",
            id=alias,
            source=self.source(source),
            side=side,
            kind=reference.kind,  # type: ignore[arg-type]
            origin=origin,
            target=target,
            name=self.name(reference.name) if reference.name else None,
            resolution=quality,  # type: ignore[arg-type]
            change=link.change,  # type: ignore[arg-type]
            awaited=reference.awaited,
            result_ignored=reference.dropped and not reference.awaited,
            writes=reference.write,
            arguments=reference.arguments,
        )
        return alias

    def _relation(
        self, kind: str, source: str, side: Side, origin: str | None, target: str | None
    ) -> str | None:
        """A structural link that has no single line of code behind it."""
        if not origin or not target or origin == target:
            return None
        alias = self.aliases.issue("f", (kind, origin, target))
        if alias not in self.facts:
            self.atoms[alias] = self.atoms[origin]
            self.facts[alias] = LinkFact(
                type="link",
                id=alias,
                source=self.source(source),
                side=side,
                kind=kind,  # type: ignore[arg-type]
                origin=origin,
                target=target,
                resolution="exact",
                change="unchanged",
            )
        return alias

    def topic(self, side: Side, name: str) -> str | None:
        world = self._world(side)
        found = world.topics.get(name)
        if found is None:
            return None
        alias = self.aliases.issue("f", ("topic", side, name))
        if alias in self.facts:
            return alias
        now, before = self._message(world, name), self._message(self.comparison.base, name)
        after = self._message(self.comparison.head, name)
        change = "unchanged"
        if not before[0]:
            change = "added"
        elif not after[0]:
            change = "removed"
        elif before != after:
            change = "changed"

        def ends(sites: list[Site]) -> list[str]:
            found = [self.entity(s.source, side, s.reference.origin) for s in sites[:MAX_CALLERS]]
            return list(dict.fromkeys(filter(None, found)))

        self.facts[alias] = TopicFact(
            type="topic",
            id=alias,
            side=side,
            name=self.name(name.removeprefix("type:")),
            publishers=ends(found.publishers),
            subscribers=ends(found.subscribers),
            sent=[self.name(item) for item in now[1]],
            read=[self.name(item) for item in now[2]],
            sent_is_complete=now[3],
            change=change,  # type: ignore[arg-type]
        )
        site = (found.publishers or found.subscribers)[0]
        self.atoms[alias] = self.comparison.site_atom(
            "context", world, site, name.removeprefix("type:")
        )
        return alias

    @staticmethod
    def _message(world: World, name: str) -> tuple[bool, list[str], list[str], bool]:
        topic = world.topics.get(name)
        if topic is None:
            return False, [], [], False
        shapes = [world.payload(site) for site in topic.publishers]
        sent = {field for shape in shapes if shape for field in shape.fields}
        read = {plain(item.name) for site in topic.subscribers for item in world.consumed(site)[1]}
        complete = bool(shapes) and all(shape and shape.complete for shape in shapes)
        return bool(topic.publishers), sorted(sent), sorted(read), complete

    def setting(self, source: str, reference: Reference) -> str | None:
        origin = self.entity(source, "head", reference.origin)
        if origin is None:
            return None
        alias = self.aliases.issue("f", ("setting", source, plain(reference.name)))
        if alias not in self.facts:
            running = [f for f in self.context if f.source == source and f.kind == "workload"]
            known = {plain(key) for fact in running for key in fact.keys}
            configured = "unknown"
            if plain(reference.name) in known:
                configured = "yes"
            elif running and all(fact.keys_complete for fact in running):
                configured = "no"
            world = self.comparison.head
            self.atoms[alias] = self.comparison.site_atom(
                "context", world, Site(source, reference), reference.name
            )
            self.facts[alias] = SettingFact(
                type="setting",
                id=alias,
                source=self.source(source),
                name=self.name(reference.name),
                used_by=origin,
                has_default=reference.default,
                configured=configured,  # type: ignore[arg-type]
            )
        return alias

    def signals(self) -> list[str]:
        """Closed observations only: a failed build is a word here, never its log."""
        found = []
        for fact in self.context:
            if fact.signal is None or (fact.source and fact.source not in self.comparison.pairs):
                continue
            alias = self.aliases.issue("f", ("signal", fact.source, fact.signal))
            self.facts[alias] = SignalFact(
                type="signal",
                id=alias,
                source=self.source(fact.source) if fact.source else None,
                signal=fact.signal,
            )
            found.append(alias)
        return list(dict.fromkeys(found))

    # --- neighbourhoods -------------------------------------------------------------

    def links(self, source: str, change: Change) -> list[Link]:
        """What a changed function refers to now, and what it no longer refers to."""

        old = change.before or (change.counterpart if change.kind == "added" else None)
        new = change.after or (change.counterpart if change.kind == "removed" else None)
        names = self.comparison.deltas[source].names(old, new) if old and new else {}

        def identity(item: Reference) -> tuple:
            return (item.kind, item.name, item.receiver, item.text, item.awaited)

        def was(item: Reference) -> tuple:
            """The same reference, had it been written with the names used now."""
            receiver, text = renamed(item.receiver, names), renamed_text(item.text, names)
            return (item.kind, item.name, receiver, text, item.awaited)

        before = self.comparison.calls(self.comparison.base, source, old) if old else []
        after = self.comparison.calls(self.comparison.head, source, new) if new else []
        left = Counter(was(item) for item, _ in before)
        found = []
        for reference, resolution in after:
            known = left[identity(reference)] > 0
            left[identity(reference)] -= known
            state = "unchanged" if known else "added"
            found.append(Link(reference, resolution, "head", state))
        for reference, resolution in before:
            if left[was(reference)] > 0:
                left[was(reference)] -= 1
                found.append(Link(reference, resolution, "base", "removed"))
        return [item for item in found if item.reference.kind in LINKS | {"config"}]

    def around(self, source: str, side: Side, key: str) -> list[str]:
        """An entity with its callers, handlers, bases and implementers."""
        world = self._world(side)
        graph = world.graphs[source]
        entity = graph.entities.get(key)
        this = self.entity(source, side, key)
        if entity is None or this is None:
            return []
        found: list[str | None] = [this]
        for site in world.callers.get((source, key), [])[:MAX_CALLERS]:
            resolution = Resolution("resolved", source, (key,), "exact")
            for reference, known in world.outgoing[(site.source, site.reference.origin)]:
                if reference is site.reference:
                    resolution = known
            found.append(
                self.link(site.source, Link(site.reference, resolution, side, "unchanged"))
            )
        if entity.kind == "endpoint" and (served := self.handler(world, source, entity)):
            handler = self.entity(served[0], side, served[1])
            found += [handler, self._relation("handles", source, side, handler, this)]
        if entity.kind == "type":
            for at, base in world.bases(graph, entity)[0][:MAX_CALLERS]:
                target = self.entity(at.source, side, base.key)
                found.append(self._relation("extends", source, side, this, target))
            for owner, item in world.implementers.get((source, key), [])[:MAX_CALLERS]:
                origin = self.entity(owner, side, item.key)
                found.append(self._relation("extends", owner, side, origin, this))
        return [item for item in dict.fromkeys(found) if item]

    def handler(self, world: World, source: str, endpoint: Entity) -> tuple[str, str] | None:
        """The function that serves an endpoint, which may be declared on it or name it."""
        graph = world.graphs[source]
        owner = graph.entities.get(endpoint.container)
        if endpoint.handler:
            hit = world.locate(
                graph,
                graph.files[endpoint.path],
                endpoint.container or endpoint.key,
                endpoint.handler,
            )
            return (hit.source, hit.entity) if hit and hit.entity else None
        return (source, owner.key) if owner and owner.kind == "function" else None

    def handlers(self, world: World) -> set[tuple[str, str]]:
        if id(world) not in self._handlers:
            self._handlers[id(world)] = {
                found
                for name, graph in world.graphs.items()
                for entity in graph.entities.values()
                if entity.kind == "endpoint" and (found := self.handler(world, name, entity))
            }
        return self._handlers[id(world)]

    def _describe(self, source: str, change: Change) -> list[str]:
        """Everything a reviewer should know about one change."""
        found: list[str | None] = []
        for side, entity in (("base", change.before), ("head", change.after)):
            if entity:
                found += self.around(source, side, entity.key)  # type: ignore[arg-type]
        for link in self.links(source, change)[:MAX_LINKS]:
            found.append(self.link(source, link))
        for name in self.topics_of(source, change):
            found += [self.topic("base", name), self.topic("head", name)]
        return [item for item in dict.fromkeys(found) if item]

    def topics_of(self, source: str, change: Change) -> list[str]:
        """Topics that a changed function or message type takes part in."""
        keys = {
            entity.container if entity.kind == "field" else entity.key
            for entity in (change.before, change.after)
            if entity
        }
        found = []
        for world in (self.comparison.base, self.comparison.head):
            for name, topic in world.topics.items():
                for site in [*topic.publishers, *topic.subscribers]:
                    shape = world.payload(site)
                    if (site.source == source and site.reference.origin in keys) or (
                        shape and shape.source == source and shape.entity.key in keys
                    ):
                        found.append(name)
        return list(dict.fromkeys(found))

    def from_atom(self, atom: Atom) -> list[str]:
        """The facts behind one piece of a deterministic candidate."""
        found: list[str | None] = [self.entity(atom.source, atom.side, atom.entity)]
        for side in (atom.side, "base", "head"):
            index = self._index(atom.source, side)  # type: ignore[arg-type]
            reference = index.get((atom.path, atom.line, atom.kind, atom.entity))
            if reference is None:
                continue
            world = self._world(side)  # type: ignore[arg-type]
            if reference.kind in ("publish", "subscribe"):
                for name, topic in world.topics.items():
                    if any(
                        site.reference is reference for site in topic.publishers + topic.subscribers
                    ):
                        found += [self.topic("base", name), self.topic("head", name)]
            resolution = next(
                known
                for item, known in world.outgoing[(atom.source, reference.origin)]
                if item is reference
            )
            found.append(self.link(atom.source, Link(reference, resolution, side, "unchanged")))  # type: ignore[arg-type]
            break
        return [item for item in dict.fromkeys(found) if item]

    def _index(self, source: str, side: Side) -> dict[tuple, Reference]:
        if (source, side) not in self._sites:
            self._sites[(source, side)] = {
                (item.path, item.line, item.kind, item.origin): item
                for item in self._world(side).graphs[source].references
            }
        return self._sites[(source, side)]

    # --- dossiers -------------------------------------------------------------------

    def _focuses(self, source: str, change: Change) -> Iterator[Category]:
        """Which passes have something to say about a change."""
        delta = self.comparison.deltas[source]
        entity = change.entity
        graph = delta.head if change.after else delta.base
        if graph.is_test(entity.key):
            if "test" in entity.traits:
                yield "tests"
            return
        old = change.before or change.counterpart
        new = change.after or change.counterpart
        moved = (old.traits if old else set()) ^ (new.traits if new else set())
        traits = (old.traits if old else set()) | (new.traits if new else set())
        if entity.kind == "endpoint":
            yield from ("contracts", "security")
        if change.kind == "removed" or change.aspects & {
            "signature",
            "type",
            "visibility",
            "bases",
            "wire_name",
        }:
            yield "compatibility"
        if entity.kind in ("type", "field") and self.topics_of(source, change):
            yield "contracts"
        if entity.kind == "type" and moved & {"authorization", "anonymous"}:
            yield "security"
        if entity.kind != "function":
            return
        links = self.links(source, change)
        edited = [item for item in links if item.change != "unchanged"]
        world = self.comparison.head if change.after else self.comparison.base
        callers = world.callers.get((source, entity.key), [])
        if any(site.source != source for site in callers):
            yield "compatibility"
        if any(item.reference.kind in ("publish", "subscribe", "request") for item in edited):
            yield "contracts"
        if moved & {"authorization", "anonymous"} or (source, entity.key) in self.handlers(world):
            yield "security"
        outward = [
            item
            for item in edited
            if item.reference.awaited
            or item.reference.write
            or item.reference.kind in ("publish", "request")
        ]
        if moved & {"error_handling", "cancellation"} or outward:
            yield "reliability"
        if traits & {"lock"} or moved & {"async"} or any(i.reference.awaited for i in edited):
            yield "concurrency"
        if moved & {"transaction"} or any(item.reference.write for item in edited):
            yield "data"
        if links or change.kind != "added":
            yield "tests"
        if any(item.reference.kind == "config" and item.change == "added" for item in links):
            yield "deployment"

    def plan(self, candidates: list[Candidate]) -> dict[Category, list[Sealed]]:
        """The dossiers of every pass that has something to examine."""
        groups: dict[Category, list[Group]] = defaultdict(list)
        for candidate in candidates:
            alias = self.aliases.issue("c", candidate.fingerprint)
            self.candidates[alias] = candidate
            cited = list(dict.fromkeys(f for a in candidate.atoms for f in self.from_atom(a)))
            self.candidate_facts[alias] = cited
            wider = [f for fact in cited for f in self._beside(fact)]
            groups[candidate.category].append(Group([*cited, *wider], alias))
        for source, delta in self.comparison.deltas.items():
            for change in delta.changes:
                focuses = list(dict.fromkeys(self._focuses(source, change)))
                if focuses:
                    facts = self._describe(source, change)
                    for focus in focuses:
                        groups[focus].append(Group(facts))
        signals = self.signals()
        return {
            focus: [
                self._dossier("review", focus, part, signals if focus in SIGNALS_FOR else [])
                for part in _pack(groups[focus], self._closure)
            ]
            for focus in FOCUSES
            if groups.get(focus)
        }

    def verification(
        self, focus: Category, candidates: list[str], hypotheses: list[HypothesisItem]
    ) -> list[Sealed]:
        """The same claims with a wider view, so that counter-evidence can be found."""
        groups = []
        for alias in candidates:
            cited = self.candidate_facts[alias]
            groups.append(Group([*cited, *self._wider(cited)], alias))
        for item in hypotheses:
            groups.append(Group([*item.facts, *self._wider(item.facts)], item.id))
        by_id = {item.id: item for item in hypotheses}
        signals = self.signals() if focus in SIGNALS_FOR else []
        return [
            self._dossier("verify", focus, part, signals, by_id)
            for part in _pack(groups, self._closure)
        ]

    def _wider(self, facts: Iterable[str]) -> list[str]:
        """Everything within two steps, nearest first, up to a technical limit."""
        found = dict.fromkeys(item for fact in facts for item in self._beside(fact))
        for alias in self._closure(found):
            if len(found) >= MAX_WIDER:
                break
            found |= dict.fromkeys(self._beside(alias))
        return list(found)

    def _beside(self, alias: str) -> list[str]:
        """Neighbours of the entity behind a fact, including what it calls."""
        key = self.aliases.key(alias)
        if not isinstance(key, tuple) or key[0] != "entity":
            return []
        _, source, side, name = key
        found: list[str | None] = [*self.around(source, side, name)]
        for reference, resolution in self._world(side).outgoing.get((source, name), [])[:MAX_LINKS]:
            if reference.kind in LINKS:
                found.append(self.link(source, Link(reference, resolution, side, "unchanged")))
        return [item for item in found if item]

    def _closure(self, facts: Iterable[str]) -> list[str]:
        """Add every fact that another one refers to, so no alias dangles."""
        found: dict[str, None] = {}
        queue = list(facts)
        while queue:
            alias = queue.pop(0)
            if alias not in found:
                found[alias] = None
                queue += references(self.facts[alias])
        return list(found)

    def _dossier(
        self,
        stage: Any,
        focus: Category,
        groups: list[Group],
        signals: list[str],
        hypotheses: dict[str, HypothesisItem] | None = None,
    ) -> Sealed:
        facts = self._closure([*(f for group in groups for f in group.facts), *signals])
        items = [group.candidate for group in groups if group.candidate]
        dossier = Dossier(
            stage=stage,
            focus=focus,
            sources=self.sources(),
            facts=[self.facts[alias] for alias in facts],
            candidates=[
                CandidateItem(
                    id=alias,
                    rule=self.candidates[alias].rule,
                    strength=self.candidates[alias].strength,
                    severity=self.candidates[alias].severity or "low",
                    facts=self.candidate_facts[alias],
                    rollouts=self.candidates[alias].rollouts,
                )
                for alias in items
                if alias in self.candidates
            ],
            hypotheses=[hypotheses[alias] for alias in items if hypotheses and alias in hypotheses],
        )
        return seal(dossier, self.aliases, frozenset(RULES))


def references(fact: AnyFact) -> list[str]:
    match fact:
        case EntityFact():
            found = [fact.within, fact.other_side]
        case LinkFact():
            found = [fact.origin, fact.target]
        case TopicFact():
            found = [*fact.publishers, *fact.subscribers]
        case SettingFact():
            found = [fact.used_by]
        case _:
            found = []
    return [item for item in found if item]


def _pack(groups: list[Group], closure: Any) -> list[list[Group]]:
    """Split work by the technical size of a request. Nothing is ever dropped."""
    parts: list[list[Group]] = []
    current: list[Group] = []
    held: set[str] = set()
    for group in groups:
        added = set(closure(group.facts)) - held
        if current and len(held) + len(added) > MAX_FACTS:
            parts.append(current)
            current, held, added = [], set(), set(closure(group.facts))
        current.append(group)
        held |= added
    return [*parts, current] if current else parts


__all__ = ["Entity", "Notebook", "references"]

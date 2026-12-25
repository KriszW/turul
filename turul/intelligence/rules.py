"""Deterministic change rules.

Contract rules compare *worlds*: the reviewed sources as they would run together
when the primary change, the related changes or both are deployed. A problem is
reported only when the base world does not already have it. Behaviour rules
compare each source with itself.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

from ..contracts import Category, Fact, Rollout, Severity
from .compare import Change, Delta
from .conventions import plain
from .graph import FieldRead, Resolution, Shape, Site, SourceGraph, World
from .model import Entity, Parameter, Reference

Side = Literal["base", "head"]
Role = Literal["change", "dependent", "counterpart", "context"]
Strength = Literal["proven", "indicated"]
ROLLOUTS: tuple[Rollout, ...] = ("primary-first", "related-first", "combined")
MAX_ATOMS = 24


class Rule(NamedTuple):
    category: Category
    severity: Severity
    title: str
    explanation: str
    verify: str


RULES: dict[str, Rule] = {
    "symbol_removed": Rule(
        "compatibility",
        "high",
        "{symbol} is gone but {consumer} still uses it",
        "This change removes or renames {symbol} in {owner}. Code in {consumer} still refers to "
        "it, so that code will not compile or will fail when it runs.",
        "Build {consumer} against this version of {owner}, or search it for {symbol}.",
    ),
    "symbol_missing": Rule(
        "compatibility",
        "medium",
        "{consumer} uses {symbol}, which does not exist in this version",
        "New code in {consumer} refers to {symbol}, but {owner} does not declare it.",
        "Build {consumer} against this version of {owner}.",
    ),
    "call_mismatch": Rule(
        "compatibility",
        "high",
        "Calls to {symbol} no longer match its parameters",
        "The parameters of {symbol} changed, and callers in {consumer} pass arguments that no "
        "available version accepts.",
        "Build {consumer} and update the listed calls.",
    ),
    "member_unimplemented": Rule(
        "compatibility",
        "high",
        "{consumer} does not implement {symbol}",
        "{symbol} is required by its interface or base type, but a type in {consumer} that "
        "implements it has no matching member.",
        "Build {consumer} against this version of {owner}.",
    ),
    "message_field_missing": Rule(
        "contracts",
        "high",
        "{consumer} reads {field} from {topic}, but {owner} does not send it",
        "The message published to {topic} by {owner} has no {field} field, while {consumer} "
        "reads it. {consumer} will see an empty value or fail to process the message.",
        "Publish a message with the new {owner} and process it with {consumer}.",
    ),
    "message_type_conflict": Rule(
        "contracts",
        "high",
        "{field} on {topic} changes type for {consumer}",
        "{owner} sends {field} as {sent}, but {consumer} reads it as {expected}.",
        "Deserialize a message from the new {owner} with {consumer}.",
    ),
    "topic_without_publisher": Rule(
        "contracts",
        "high",
        "{consumer} listens to {topic}, but nothing publishes it any more",
        "The code that published {topic} was removed or now uses another name, so {consumer} "
        "will stop receiving messages.",
        "Check which topic the new version of {owner} publishes to.",
    ),
    "endpoint_removed": Rule(
        "contracts",
        "high",
        "{consumer} still calls {endpoint}, which {owner} removes",
        "No reviewed service answers {endpoint} after this change, while {consumer} still "
        "requests it. The link is inferred from the route because the host is configured.",
        "Call {endpoint} on the new version of {owner}.",
    ),
    "authorization_removed": Rule(
        "security",
        "critical",
        "{endpoint} no longer requires authorization",
        "{endpoint} was protected before this change. No authorization requirement on the "
        "endpoint, its type or the application is visible now.",
        "Send the request without credentials and expect it to be rejected.",
    ),
    "endpoint_without_authorization": Rule(
        "security",
        "high",
        "New endpoint {endpoint} has no visible authorization",
        "Other endpoints next to {endpoint} require authorization, but this one does not and "
        "is not explicitly marked as public.",
        "Send the request without credentials and expect it to be rejected.",
    ),
    "transaction_removed": Rule(
        "data",
        "high",
        "{symbol} makes several writes without its transaction",
        "{symbol} used to group its writes in a transaction. It still makes more than one "
        "write, so a failure in between now leaves partial data.",
        "Make the second write fail and check that the first one is rolled back.",
    ),
    "lock_removed": Rule(
        "concurrency",
        "high",
        "{symbol} no longer takes its lock",
        "{symbol} used to run under a lock. No lock is visible in it, its callers or the code "
        "it calls directly.",
        "Run {symbol} concurrently and check the shared state it changes.",
    ),
    "error_handling_removed": Rule(
        "reliability",
        "medium",
        "{symbol} no longer handles errors",
        "{symbol} used to handle failures itself. They now reach its callers.",
        "Make a dependency of {symbol} fail and check how its callers behave.",
    ),
    "cancellation_removed": Rule(
        "reliability",
        "low",
        "{symbol} can no longer be cancelled",
        "{symbol} used to accept a cancellation signal, so abandoned work now keeps running.",
        "Abort a request that reaches {symbol} and check that the work stops.",
    ),
    "await_removed": Rule(
        "concurrency",
        "high",
        "{symbol} no longer waits for {callee}",
        "The call to {callee} was awaited before. Its result is now ignored, so failures are "
        "lost and later steps can run before it finishes.",
        "Make {callee} fail and check that {symbol} reports the failure.",
    ),
    "tests_removed": Rule(
        "tests",
        "medium",
        "Tests that covered the changed {symbol} are removed",
        "This change removes tests that reached {symbol} and also changes {symbol}. No "
        "remaining test in {owner} is known to reach it.",
        "Restore the tests or add new ones for {symbol}, then run them against this change.",
    ),
    "config_missing": Rule(
        "deployment",
        "high",
        "{setting} is required but not configured where {owner} runs",
        "New code reads {setting} without a default. The complete list of settings on the "
        "running workload does not contain it.",
        "Add {setting} to the workload before deploying this version.",
    ),
}


@dataclass(frozen=True, slots=True)
class Atom:
    """One located fact that a candidate rests on."""

    role: Role
    side: Side
    source: str
    path: str
    line: int
    end_line: int
    kind: str
    name: str
    # The entity itself, or for a reference the entity that contains it.
    entity: str
    language: str
    change: str = "unchanged"


@dataclass(slots=True)
class Candidate:
    rule: str
    strength: Strength
    atoms: list[Atom]
    params: dict[str, str]
    rollouts: list[Rollout] = field(default_factory=lambda: list[Rollout](["combined"]))
    severity: Severity | None = None

    def __post_init__(self) -> None:
        self.severity = self.severity or RULES[self.rule].severity

    @property
    def category(self) -> Category:
        return RULES[self.rule].category

    @property
    def fingerprint(self) -> str:
        """The same for the same problem in a later revision of the change."""
        sources = sorted({(atom.source, atom.entity, atom.role) for atom in self.atoms})
        text = repr((self.rule, sorted(self.params.items()), sources))
        return hashlib.sha256(text.encode()).hexdigest()[:20]


@dataclass(slots=True)
class _Violation:
    rule: str
    identity: tuple
    group: tuple
    strength: Strength
    causes: list[Atom]
    atoms: list[Atom]
    params: dict[str, str]


def label(entity: Entity) -> str:
    """A readable name: ``Type.member`` rather than the full key."""
    name = entity.key.split("::", 1)[-1].split("@", 1)[0].split("#", 1)[0]
    parts = [part for part in name.split(".") if part and not part.startswith("~")]
    if entity.kind == "endpoint":
        return entity.name
    if entity.kind == "module":
        return entity.path
    return ".".join(parts[-2:]).replace(".ctor", "constructor")


class Comparison:
    """Every reviewed source at base and at head, with the rules that compare them."""

    def __init__(self, primary: str, pairs: Mapping[str, tuple[SourceGraph, SourceGraph]]):
        self.primary = primary
        self.pairs = dict(pairs)
        self.deltas = {name: Delta(base, head) for name, (base, head) in pairs.items()}
        self._worlds: dict[tuple[str, ...], World] = {}
        self.base = self.world(())
        self.head = self.world(tuple(self.pairs))

    def world(self, at_head: Iterable[str]) -> World:
        """The sources as deployed when only ``at_head`` have been updated."""
        changed = {name for name, (base, head) in self.pairs.items() if base is not head}
        key = tuple(sorted(set(at_head) & changed))
        if key not in self._worlds:
            self._worlds[key] = World(
                head if name in key else base for name, (base, head) in self.pairs.items()
            )
        return self._worlds[key]

    def rollouts(self) -> dict[Rollout, World]:
        related = [name for name in self.pairs if name != self.primary]
        return {
            "primary-first": self.world([self.primary]),
            "related-first": self.world(related),
            "combined": self.head,
        }

    def side(self, world: World, source: str) -> Side:
        return "head" if world.graphs[source] is self.pairs[source][1] else "base"

    # --- candidates -----------------------------------------------------------

    def candidates(self, facts: Iterable[Fact] = ()) -> list[Candidate]:
        found = [*self._contracts(), *self._behaviour(), *self._configuration(list(facts))]
        order = ("critical", "high", "medium", "low")
        return sorted(
            found, key=lambda c: (order.index(c.severity or "low"), c.rule, c.fingerprint)
        )

    def _contracts(self) -> list[Candidate]:
        before = {item.identity for item in self._violations(self.base)}
        grouped: dict[tuple, dict[Rollout, list[_Violation]]] = defaultdict(dict)
        results: dict[int, list[_Violation]] = {}
        for rollout, world in self.rollouts().items():
            if world is self.base:
                continue
            if id(world) not in results:
                results[id(world)] = [
                    item
                    for item in self._violations(world)
                    if item.identity not in before and item.causes
                ]
            for item in results[id(world)]:
                grouped[(item.rule, *item.group)].setdefault(rollout, []).append(item)
        found = []
        for (rule, *_), by_rollout in grouped.items():
            shown = by_rollout.get("combined") or next(iter(by_rollout.values()))
            atoms = list(
                dict.fromkeys(
                    [atom for item in shown for atom in item.causes]
                    + [atom for item in shown for atom in item.atoms]
                )
            )
            strength: Strength = (
                "proven" if any(item.strength == "proven" for item in shown) else "indicated"
            )
            candidate = Candidate(
                rule,
                strength,
                atoms[:MAX_ATOMS],
                shown[0].params,
                [name for name in ROLLOUTS if name in by_rollout],
            )
            if self._only_tests(atoms):
                candidate.severity = "low"
            found.append(candidate)
        return found

    def _only_tests(self, atoms: list[Atom]) -> bool:
        users = [atom for atom in atoms if atom.role == "dependent"]
        return bool(users) and all(
            self.pairs[atom.source][atom.side == "head"].is_test(atom.entity) for atom in users
        )

    # --- atoms ----------------------------------------------------------------

    def _entity_atom(self, role: Role, side: Side, source: str, entity: Entity) -> Atom:
        delta = self.deltas[source]
        change = (delta.by_base if side == "base" else delta.by_head).get(entity.key)
        return Atom(
            role,
            side,
            source,
            entity.path,
            entity.line,
            entity.end_line,
            entity.kind,
            label(entity),
            entity.key,
            entity.language,
            change.kind if change else "unchanged",
        )

    def _site_atom(self, role: Role, world: World, site: Site, name: str = "") -> Atom:
        reference = site.reference
        side = self.side(world, site.source)
        owner = world.graphs[site.source].entities[reference.origin]
        delta = self.deltas[site.source]
        change = (delta.by_base if side == "base" else delta.by_head).get(owner.key)
        return Atom(
            role,
            side,
            site.source,
            reference.path,
            reference.line,
            reference.end_line,
            reference.kind,
            name or reference.name or label(owner),
            owner.key,
            owner.language,
            change.kind if change else "unchanged",
        )

    def _change_atoms(self, change: Change | None) -> list[Atom]:
        if change is None:
            return []
        found = []
        if change.before and change.kind != "added":
            found.append(self._entity_atom("change", "base", change.source, change.before))
        if change.after:
            found.append(self._entity_atom("change", "head", change.source, change.after))
        if change.kind == "removed" and change.counterpart:
            found.append(self._entity_atom("change", "head", change.source, change.counterpart))
        return found

    def _changed_in(self, world: World, source: str) -> bool:
        return self.side(world, source) == "head" and bool(self.deltas[source].changes)

    def _cause(self, world: World, source: str, *keys: str | None) -> list[Atom]:
        """The first change that explains a problem, if this world contains it."""
        if not self._changed_in(world, source):
            return []
        delta = self.deltas[source]
        for key in filter(None, keys):
            change = delta.by_head.get(key) or delta.by_base.get(key)
            if change:
                return self._change_atoms(change)
        for key in filter(None, keys):
            change = delta.touching(key, "head") or delta.touching(key, "base")
            if change:
                return self._change_atoms(change)
        return []

    # --- violations in one world ------------------------------------------------

    def _violations(self, world: World) -> list[_Violation]:
        return [
            *self._symbols(world),
            *self._implementations(world),
            *self._messages(world),
            *self._publishers(world),
            *self._endpoints(world),
        ]

    def _base_resolutions(self) -> dict[tuple[str, tuple], Resolution]:
        if self._resolved_before is None:
            self._resolved_before = {
                (graph.source, reference.identity): resolution
                for graph in self.base.graphs.values()
                for reference, resolution in self.base.links(graph)
                if resolution.status == "resolved"
            }
        return self._resolved_before

    _resolved_before: dict[tuple[str, tuple], Resolution] | None = None

    def _symbols(self, world: World) -> Iterator[_Violation]:
        before = self._base_resolutions()
        for graph in world.graphs.values():
            for reference, resolution in world.links(graph):
                if reference.kind not in ("call", "construct", "read", "use"):
                    continue
                site = Site(graph.source, reference)
                if resolution.status == "resolved":
                    if problem := self._arity(world, site, resolution):
                        yield problem
                    continue
                known = before.get((graph.source, reference.identity))
                if known:
                    owner = world.graphs[known.source]
                    if any(target in owner.entities for target in known.targets):
                        continue
                    yield self._removed(world, site, known)
                elif resolution.status == "missing":
                    if problem := self._missing(world, site, resolution):
                        yield problem

    def _removed(self, world: World, site: Site, known: Resolution) -> _Violation:
        target = self.pairs[known.source][0].entities[known.targets[0]]
        delta = self.deltas[known.source]
        change = delta.by_base.get(target.key)
        moved = bool(change and change.counterpart and change.counterpart.name == target.name)
        inside = known.source == site.source
        return _Violation(
            "symbol_removed",
            ("symbol", site.source, site.reference.identity),
            (site.source, known.source, target.key),
            "proven" if inside and known.quality == "exact" and not moved else "indicated",
            self._cause(world, known.source, target.key),
            [self._site_atom("dependent", world, site)],
            {"symbol": label(target), "owner": known.source, "consumer": site.source},
        )

    def _missing(self, world: World, site: Site, found: Resolution) -> _Violation | None:
        within = world.graphs[found.source].entities.get(found.within or "")
        if within is None:
            return None
        name = site.reference.name
        # The member may have been removed while this reference was being edited.
        key = f"{within.key}.{name}"
        delta = self.deltas[found.source]
        gone = delta.by_base.get(key) if self._changed_in(world, found.source) else None
        removed = bool(gone and gone.kind == "removed")
        causes = self._change_atoms(gone) if removed else []
        causes = causes or self._cause(world, site.source, site.reference.origin)
        counterpart = self._entity_atom(
            "counterpart", self.side(world, found.source), found.source, within
        )
        return _Violation(
            "symbol_removed" if removed else "symbol_missing",
            ("symbol", site.source, site.reference.identity),
            (site.source, found.source, key),
            "proven"
            if removed and found.source == site.source and found.quality == "exact"
            else "indicated",
            causes,
            [self._site_atom("dependent", world, site), counterpart],
            {
                "symbol": f"{label(within)}.{name}" if within.kind == "type" else name,
                "owner": found.source,
                "consumer": site.source,
            },
        )

    def _arity(self, world: World, site: Site, resolution: Resolution) -> _Violation | None:
        reference = site.reference
        if reference.kind not in ("call", "construct") or reference.arguments is None:
            return None
        graph = world.graphs[resolution.source]
        targets = [graph.entities[key] for key in resolution.targets if key in graph.entities]
        if targets and targets[0].kind == "type":
            constructors = world.constructors(graph, targets[0])
            if constructors is None:
                return None
            targets = constructors
        if not targets or any(
            item.parameters is None or item.kind not in ("function", "type") for item in targets
        ):
            return None
        caller = world.graphs[site.source].files[reference.path].language
        if any(accepts(item.parameters or [], reference, caller) for item in targets):
            return None
        causes = self._cause(world, resolution.source, *(item.key for item in targets))
        # An overload may have been removed while others remain.
        if not causes and self._changed_in(world, resolution.source):
            before = self._base_resolutions().get((site.source, reference.identity))
            causes = self._cause(world, resolution.source, *(before.targets if before else ()))
        causes = causes or self._cause(world, site.source, reference.origin)
        side = self.side(world, resolution.source)
        exact = resolution.source == site.source and resolution.quality == "exact"
        return _Violation(
            "call_mismatch",
            ("arity", site.source, reference.identity, reference.arguments, reference.named),
            (site.source, resolution.source, targets[0].key),
            "proven" if exact and caller != "javascript" else "indicated",
            causes,
            [
                self._site_atom("dependent", world, site),
                self._entity_atom("counterpart", side, resolution.source, targets[0]),
            ],
            {"symbol": label(targets[0]), "owner": resolution.source, "consumer": site.source},
        )

    def _implementations(self, world: World) -> Iterator[_Violation]:
        for (source, key), implementers in world.implementers.items():
            graph = world.graphs[source]
            required = [
                item
                for members in graph.members.get(key, {}).values()
                for item in members
                if "abstract" in item.traits and item.kind == "function"
            ]
            for owner, kind in implementers if required else []:
                if kind.traits & {"abstract", "accessors"} or kind.open:
                    continue
                at = world.graphs[owner]
                ancestors, complete = world.bases(at, kind)
                if not complete:
                    continue
                for member in required:
                    provided = [
                        item
                        for place, base in [(at, kind), *ancestors]
                        for item in place.members.get(base.key, {}).get(member.name, [])
                        if "abstract" not in item.traits
                        and (item.kind != "function" or _same_arity(item, member))
                    ]
                    if provided:
                        continue
                    causes = self._cause(world, source, member.key)
                    causes = causes or self._cause(world, owner, f"{kind.key}.{member.name}")
                    causes = causes or self._cause(world, owner, kind.key)
                    yield _Violation(
                        "member_unimplemented",
                        (
                            "implements",
                            owner,
                            kind.key,
                            source,
                            member.key,
                            len(member.parameters or []),
                        ),
                        (owner, source, member.key),
                        "proven" if owner == source else "indicated",
                        causes,
                        [
                            self._entity_atom("dependent", self.side(world, owner), owner, kind),
                            self._entity_atom(
                                "counterpart", self.side(world, source), source, member
                            ),
                        ],
                        {"symbol": label(member), "owner": source, "consumer": owner},
                    )

    # --- messages -------------------------------------------------------------

    def _messages(self, world: World) -> Iterator[_Violation]:
        for topic in world.topics.values():
            publishers = [
                (site, shape)
                for site in topic.publishers
                if not world.graphs[site.source].is_test(site.reference.origin)
                and (shape := world.payload(site))
            ]
            for site in topic.subscribers:
                if world.graphs[site.source].is_test(site.reference.origin):
                    continue
                consumer, reads = world.consumed(site)
                needed: dict[str, list[FieldRead]] = defaultdict(list)
                for item in reads:
                    needed[plain(item.name)].append(item)
                for publisher, shape in publishers:
                    for key, uses in needed.items():
                        yield from self._field(
                            world, topic.name, publisher, shape, site, consumer, key, uses
                        )

    def _field(
        self,
        world: World,
        topic: str,
        publisher: Site,
        shape: Shape,
        subscriber: Site,
        consumer: Shape | None,
        key: str,
        uses: list[FieldRead],
    ) -> Iterator[_Violation]:
        sent = shape.fields.get(key)
        expected = uses[0].entity
        name = uses[0].name
        exact = bool(sent and sent.explicit and expected and expected.wire)
        matches = sent is not None and (not exact or sent.name == name)
        if matches and sent:
            theirs = expected.value_class if expected else "unknown"
            if "unknown" in (theirs, sent.value_class) or theirs == sent.value_class:
                return
            rule, extra = "message_type_conflict", {"sent": sent.value_class, "expected": theirs}
        elif shape.complete:
            rule, extra = "message_field_missing", {}
        else:
            return
        causes = self._field_cause(world, shape, key)
        if consumer and not causes:
            causes = self._cause(
                world, consumer.source, expected.key if expected else None, consumer.entity.key
            )
        causes = causes or self._cause(
            world,
            subscriber.source,
            *(use.site.reference.origin for use in uses if use.site),
            subscriber.reference.origin,
        )
        causes = causes or self._cause(world, publisher.source, publisher.reference.origin)
        atoms = [self._site_atom("dependent", world, use.site) for use in uses if use.site]
        if expected and consumer:
            atoms.append(
                self._entity_atom(
                    "dependent", self.side(world, consumer.source), consumer.source, expected
                )
            )
        atoms.append(self._site_atom("counterpart", world, publisher, topic))
        shown = topic.removeprefix("type:")
        optional = bool(
            expected
            and expected.optional
            and "validated" not in (consumer.entity.traits if consumer else ())
        )
        yield _Violation(
            rule,
            (
                rule,
                topic,
                publisher.source,
                publisher.reference.origin,
                subscriber.source,
                subscriber.reference.origin,
                key,
                *sorted(extra.values()),
            ),
            (topic, publisher.source, subscriber.source, key),
            "indicated" if optional and rule == "message_field_missing" else "proven",
            causes,
            atoms,
            {
                "field": name,
                "topic": shown,
                "owner": publisher.source,
                "consumer": subscriber.source,
                **extra,
            },
        )

    def _field_cause(self, world: World, shape: Shape, key: str) -> list[Atom]:
        """The producer-side edit that removed, renamed or retyped a field."""
        if not self._changed_in(world, shape.source):
            return []
        delta = self.deltas[shape.source]
        for change in delta.changes:
            entity = change.before
            if (
                entity
                and entity.kind == "field"
                and plain(entity.wire or entity.name) == key
                and entity.container.split("#")[0] == shape.entity.key.split("#")[0]
            ):
                return self._change_atoms(change)
        return self._cause(world, shape.source, shape.entity.key)

    def _publishers(self, world: World) -> Iterator[_Violation]:
        for name, topic in world.topics.items():
            if topic.publishers:
                continue
            before = self.base.topics.get(name)
            if not before or not before.publishers:
                continue
            old = before.publishers[0]
            graph = world.graphs[old.source]
            causes = self._cause(world, old.source, *self._named_by(self.base, old))
            causes = causes or self._cause(world, old.source, old.reference.origin)
            dynamic = any(
                kind == "dynamic_topic" for file in graph.files.values() for kind, _ in file.gaps
            )
            for site in topic.subscribers:
                if world.graphs[site.source].is_test(site.reference.origin):
                    continue
                shown = name.removeprefix("type:")
                yield _Violation(
                    "topic_without_publisher",
                    ("publisher", name, site.source, site.reference.origin),
                    (name, site.source),
                    "indicated" if dynamic else "proven",
                    causes,
                    [
                        self._site_atom("dependent", world, site, shown),
                        self._site_atom("counterpart", self.base, old, shown),
                    ],
                    {"topic": shown, "owner": old.source, "consumer": site.source},
                )

    @staticmethod
    def _named_by(world: World, site: Site) -> list[str]:
        """Constants that make up a topic or route."""
        graph = world.graphs[site.source]
        file = graph.files[site.reference.path]
        hits = [
            world.locate(graph, file, site.reference.origin, part)
            for part in site.reference.text or ()
            if not isinstance(part, str)
        ]
        return [hit.entity for hit in hits if hit and hit.entity and hit.source == site.source]

    # --- HTTP -----------------------------------------------------------------

    def _endpoints(self, world: World) -> Iterator[_Violation]:
        for site, path in world.requests:
            method = site.reference.method or "ANY"
            if world.serving(method, path) or world.graphs[site.source].is_test(
                site.reference.origin
            ):
                continue
            before = self.base.serving(method, path)
            if not before:
                continue
            owner, endpoint = before[0]
            shown = f"{method} {path}"
            yield _Violation(
                "endpoint_removed",
                ("endpoint", site.source, site.reference.origin, method, path),
                (site.source, owner, method, path),
                "indicated",
                self._cause(world, owner, endpoint.key),
                [self._site_atom("dependent", world, site, shown)],
                {"endpoint": shown, "owner": owner, "consumer": site.source},
            )

    # --- behaviour --------------------------------------------------------------

    def _behaviour(self) -> Iterator[Candidate]:
        for source, delta in self.deltas.items():
            if delta.base is delta.head:
                continue
            yield from self._authorization(source, delta)
            for change in delta.changes:
                old, new = change.before, change.after or change.counterpart
                if not old or not new or old.kind != "function" or delta.base.is_test(old.key):
                    continue
                yield from self._lost_traits(source, change, old, new)
                yield from self._lost_awaits(source, change, old, new)
            yield from self._lost_tests(source, delta)

    def authorized(self, world: World, source: str, endpoint: Entity) -> bool | None:
        """True, False, or None when the endpoint is explicitly public."""
        graph = world.graphs[source]
        chain = [endpoint]
        if endpoint.handler:
            file = graph.files[endpoint.path]
            handler = world.entity(
                world.locate(graph, file, endpoint.container or endpoint.key, endpoint.handler)
            )
            if handler:
                chain.append(handler)
        key = endpoint.container
        while key and (entity := graph.entities.get(key)):
            chain.append(entity)
            if entity.kind == "type":
                chain += [base for _, base in world.bases(graph, entity)[0]]
            key = entity.container
        for entity in chain:
            if "anonymous" in entity.traits:
                return None
            if "authorization" in entity.traits:
                return True
        return any(
            entity.kind == "module" and "authorization" in entity.traits
            for entity in graph.entities.values()
        )

    def _authorization(self, source: str, delta: Delta) -> Iterator[Candidate]:
        def routes(graph: SourceGraph) -> dict[tuple, list[Entity]]:
            found: dict[tuple, list[Entity]] = defaultdict(list)
            for item in graph.entities.values():
                if item.kind == "endpoint" and not graph.is_test(item.key):
                    found[(item.method, item.wire)].append(item)
            return found

        before, after = routes(delta.base), routes(delta.head)
        for key, endpoints in after.items():
            endpoint = endpoints[0]
            state = self.authorized(self.head, source, endpoint)
            shown = {"endpoint": endpoint.name, "owner": source}
            if key in before:
                if state or not self.authorized(self.base, source, before[key][0]):
                    continue
                old = before[key][0]
                causes = [
                    atom
                    for entity, side in ((old, "base"), (endpoint, "head"))
                    for atom in self._change_atoms(delta.touching(entity.key, side))  # type: ignore[arg-type]
                ]
                if not causes:
                    # Protection came from the application or a base type.
                    causes = [
                        atom
                        for change in delta.changes
                        if "traits" in change.aspects
                        and change.before
                        and "authorization" in change.before.traits
                        for atom in self._change_atoms(change)
                    ]
                if causes:
                    atoms = [
                        *causes,
                        self._entity_atom("context", "base", source, old),
                        self._entity_atom("context", "head", source, endpoint),
                    ]
                    yield Candidate(
                        "authorization_removed", "proven", list(dict.fromkeys(atoms)), shown
                    )
            elif state is False:
                siblings = [
                    items[0]
                    for items in after.values()
                    if items[0] is not endpoint
                    and items[0].path == endpoint.path
                    and self.authorized(self.head, source, items[0])
                ]
                if siblings:
                    change = delta.touching(endpoint.key, "head")
                    yield Candidate(
                        "endpoint_without_authorization",
                        "indicated",
                        [
                            *self._change_atoms(change),
                            *(
                                self._entity_atom("context", "head", source, item)
                                for item in siblings[:3]
                            ),
                        ],
                        shown,
                    )

    def _calls(
        self, world: World, source: str, entity: Entity
    ) -> list[tuple[Reference, Resolution]]:
        """References made by a function, including its nested functions."""
        found = list(world.outgoing.get((source, entity.key), []))
        for members in world.graphs[source].members.get(entity.key, {}).values():
            for item in members:
                if item.kind == "function":
                    found += world.outgoing.get((source, item.key), [])
        return found

    def _lost_traits(
        self, source: str, change: Change, old: Entity, new: Entity
    ) -> Iterator[Candidate]:
        lost = old.traits - new.traits
        graph = self.head.graphs[source]
        callees = {
            trait
            for _, resolution in self._calls(self.head, source, new)
            if resolution.source == source
            for target in resolution.targets
            if target in graph.entities
            for trait in graph.entities[target].traits
        }
        callers = [
            self.head.graphs[site.source].entities[site.reference.origin].traits
            for site in self.head.callers.get((source, new.key), [])
            if not self.head.graphs[site.source].is_test(site.reference.origin)
        ]
        for trait, rule in (
            ("transaction", "transaction_removed"),
            ("lock", "lock_removed"),
            ("error_handling", "error_handling_removed"),
            ("cancellation", "cancellation_removed"),
        ):
            if trait not in lost or trait in callees:
                continue
            if trait != "cancellation" and callers and all(trait in item for item in callers):
                continue
            atoms = self._change_atoms(change)
            if trait == "transaction":
                writes = [
                    reference
                    for reference, _ in self._calls(self.head, source, new)
                    if reference.write
                ]
                if len(writes) < 2:
                    continue
                atoms += [
                    self._site_atom("context", self.head, Site(source, item)) for item in writes[:4]
                ]
            yield Candidate(rule, "indicated", atoms, {"symbol": label(new), "owner": source})

    def _lost_awaits(
        self, source: str, change: Change, old: Entity, new: Entity
    ) -> Iterator[Candidate]:
        def identity(item: Reference) -> tuple:
            return item.name, item.receiver

        awaited = {
            identity(item)
            for item, _ in self._calls(self.base, source, old)
            if item.kind == "call" and item.awaited
        }
        for reference, resolution in self._calls(self.head, source, new):
            if (
                reference.kind != "call"
                or reference.awaited
                or not reference.dropped
                or identity(reference) not in awaited
            ):
                continue
            targets = [
                self.head.graphs[resolution.source].entities[key] for key in resolution.targets
            ]
            is_async = [item for item in targets if "async" in item.traits]
            if targets and not is_async:
                continue
            yield Candidate(
                "await_removed",
                "proven" if is_async else "indicated",
                [
                    *self._change_atoms(change),
                    self._site_atom("context", self.head, Site(source, reference)),
                ],
                {
                    "symbol": label(new),
                    "callee": label(targets[0]) if targets else reference.name,
                    "owner": source,
                },
            )

    def _lost_tests(self, source: str, delta: Delta) -> Iterator[Candidate]:
        removed = [
            change
            for change in delta.changes
            if change.kind == "removed"
            and change.before
            and "test" in change.before.traits
            and not change.counterpart
        ]
        if not removed:
            return
        reached: dict[str, list[Change]] = defaultdict(list)
        for change in removed:
            assert change.before
            for key in self._reach(self.base, source, [change.before.key]):
                reached[key].append(change)
        remaining = self._reach(
            self.head,
            source,
            [key for key, item in delta.head.entities.items() if "test" in item.traits],
        )
        for key, tests in reached.items():
            change = delta.by_base.get(key)
            if not change or change.kind != "changed" or not change.after or not change.before:
                continue
            if change.before.kind != "function" or change.after.key in remaining:
                continue
            atoms = [atom for test in tests for atom in self._change_atoms(test)]
            yield Candidate(
                "tests_removed",
                "proven",
                [*atoms[:6], *self._change_atoms(change)],
                {"symbol": label(change.after), "owner": source},
            )

    def _reach(self, world: World, source: str, start: list[str], depth: int = 4) -> set[str]:
        """Production code that tests run, following resolved calls."""
        graph = world.graphs[source]
        seen: set[str] = set()
        frontier = list(start)
        for _ in range(depth):
            following = []
            for key in frontier:
                entity = graph.entities.get(key)
                if entity is None:
                    continue
                for reference, resolution in self._calls(world, source, entity):
                    if reference.kind != "call" or resolution.source != source:
                        continue
                    following += [t for t in resolution.targets if t not in seen]
            frontier = [key for key in dict.fromkeys(following) if not graph.is_test(key)]
            seen.update(frontier)
        return seen

    # --- configuration ------------------------------------------------------------

    def new_settings(self) -> Iterator[tuple[str, Reference]]:
        """Settings that only the head reads, without a default."""
        for source, delta in self.deltas.items():
            if delta.base is delta.head:
                continue
            before = {
                _setting(item.name) for item in delta.base.references if item.kind == "config"
            }
            seen = set()
            for item in delta.head.references:
                name = _setting(item.name)
                if (
                    item.kind == "config"
                    and not item.default
                    and name not in before | seen
                    and not delta.head.is_test(item.origin)
                ):
                    seen.add(name)
                    yield source, item

    def _configuration(self, facts: list[Fact]) -> Iterator[Candidate]:
        for source, reference in self.new_settings():
            running = [fact for fact in facts if fact.source == source and fact.kind == "workload"]
            lacking = [
                fact
                for fact in running
                if fact.keys_complete
                and _setting(reference.name) not in {_setting(key) for key in fact.keys}
            ]
            if not lacking:
                continue
            delta = self.deltas[source]
            atoms = self._change_atoms(delta.touching(reference.origin, "head"))
            site = self._site_atom("context", self.head, Site(source, reference), reference.name)
            yield Candidate(
                "config_missing",
                "proven",
                [*atoms, replace(site, role="change")],
                {
                    "setting": reference.name,
                    "owner": source,
                    "workload": lacking[0].title,
                    "provider": lacking[0].provider,
                },
            )


def _setting(name: str) -> str:
    """``Payments:Url``, ``Payments__Url`` and ``payments.url`` name one setting."""
    return plain(name)


def _same_arity(a: Entity, b: Entity) -> bool:
    if a.parameters is None or b.parameters is None:
        return True
    if any(item.variadic for item in a.parameters + b.parameters):
        return True
    return len(a.parameters) == len(b.parameters) or (
        # An implementation may ignore trailing parameters in TypeScript and JavaScript.
        a.language in ("typescript", "javascript") and len(a.parameters) < len(b.parameters)
    )


def accepts(parameters: list[Parameter], reference: Reference, language: str) -> bool:
    """Whether a call supplies every required parameter and nothing unknown."""
    count = reference.arguments or 0
    names = set(reference.named)
    positional = [item for item in parameters if not item.keyword_only and not item.variadic]
    variadic = any(item.variadic for item in parameters)
    if count > len(positional) and not variadic and language != "javascript":
        return False
    if not variadic and not names <= {item.name for item in parameters}:
        return False
    supplied = {item.name for item in positional[:count]} | names
    return all(item.name in supplied for item in parameters if item.required and not item.variadic)

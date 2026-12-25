"""Checks what a model claims against the facts it was given.

A model can only point at facts. Whether they form an argument is decided here: a
new problem must rest on connected facts that include a change and suit the
concern, and a refutation needs a counter-fact that really answers the claim.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from ..intelligence.graph import World
from ..privacy import Sealed
from ..privacy.dossier import (
    AnyFact,
    Check,
    EntityFact,
    LinkFact,
    ProposedHypothesis,
    SettingFact,
    TopicFact,
)
from .evidence import Notebook, references

# The safeguard that would make each problem harmless.
GUARDS = {
    "transaction_removed": "transaction",
    "partial_write_possible": "transaction",
    "lock_removed": "lock",
    "unsafe_interleaving": "lock",
    "error_handling_removed": "error_handling",
    "failure_unhandled": "error_handling",
    "cancellation_removed": "cancellation",
}
PROTECTION = {"authorization_removed", "endpoint_without_authorization", "protection_weakened"}
COVERAGE = {"tests_removed", "change_untested"}
CONSUMERS = {"contract_meaning_changed", "behaviour_change_reaches_callers"}
# A hypothesis about something a rule already reports adds nothing.
SAME_PROBLEM = {
    "behaviour_change_reaches_callers": {
        "symbol_removed",
        "symbol_missing",
        "call_mismatch",
        "member_unimplemented",
    },
    "contract_meaning_changed": {
        "message_field_missing",
        "message_type_conflict",
        "topic_without_publisher",
        "endpoint_removed",
    },
    "protection_weakened": {"authorization_removed", "endpoint_without_authorization"},
    "failure_unhandled": {"error_handling_removed", "cancellation_removed", "await_removed"},
    "unsafe_interleaving": {"lock_removed", "await_removed"},
    "partial_write_possible": {"transaction_removed"},
    "change_untested": {"tests_removed"},
    "rollout_order_matters": {
        "config_missing",
        "message_field_missing",
        "message_type_conflict",
        "topic_without_publisher",
        "endpoint_removed",
    },
}
# Elsewhere an attribute on an ordinary method is only a note: the framework never reads it.
ENFORCED_ANYWHERE = {"java", "python"}
OUTWARD = {"call", "publish", "request"}
WIRE = {"publish", "subscribe", "request"}
DEPTH = 2


class Judge:
    def __init__(self, notebook: Notebook):
        self._notebook = notebook

    # --- new problems ---------------------------------------------------------------

    def anchor(self, sealed: Sealed, item: ProposedHypothesis) -> str | None:
        """The changed entity a hypothesis is about, or None if it is not grounded."""
        facts = {fact.id: fact for fact in sealed.dossier.facts}
        cited = [facts[alias] for alias in item.facts]
        changed = [fact for fact in cited if self._changed(fact)]
        if not changed or not _connected(item.facts, facts):
            return None
        if not self._fits(item.concern, cited, facts):
            return None
        for fact in changed:
            if isinstance(fact, EntityFact) and fact.side == "head":
                return fact.id
        first = changed[0]
        match first:
            case LinkFact():
                return first.origin
            case SettingFact():
                return first.used_by
            case TopicFact():
                return next(iter([*first.publishers, *first.subscribers]), None)
            case _:
                return first.id

    def _changed(self, fact: AnyFact) -> bool:
        if isinstance(fact, SettingFact):
            return self._changed(self._notebook.facts[fact.used_by])
        return getattr(fact, "change", "unchanged") != "unchanged"

    def _fits(self, concern: str, cited: list[AnyFact], facts: dict[str, AnyFact]) -> bool:
        entities = [fact for fact in cited if isinstance(fact, EntityFact)]
        links = [fact for fact in cited if isinstance(fact, LinkFact)]
        topics = [fact for fact in cited if isinstance(fact, TopicFact)]
        settings = [fact for fact in cited if isinstance(fact, SettingFact)]

        def lost(*traits: str) -> bool:
            return any(set(traits) & set(fact.lost) for fact in entities)

        def unguarded(link: LinkFact, trait: str) -> bool:
            origin = facts[link.origin]
            return isinstance(origin, EntityFact) and trait not in origin.traits

        match concern:
            case "behaviour_change_reaches_callers":
                moved = {fact.id for fact in entities if self._changed(fact)}
                return any(fact.callers for fact in entities if fact.id in moved) or any(
                    link.target in moved for link in links
                )
            case "contract_meaning_changed":
                return bool(
                    topics
                    or [fact for fact in entities if fact.kind in ("endpoint", "field", "type")]
                    or [link for link in links if link.kind in WIRE]
                )
            case "protection_weakened":
                return lost("authorization") or any(
                    "anonymous" in fact.gained
                    or (fact.kind == "endpoint" and fact.protection != "required")
                    for fact in entities
                    if fact.side == "head"
                )
            case "failure_unhandled":
                return lost("error_handling", "cancellation") or any(
                    link.change == "added"
                    and link.kind in OUTWARD
                    and unguarded(link, "error_handling")
                    for link in links
                )
            case "unsafe_interleaving":
                return lost("lock") or any(
                    (link.awaited or link.writes or link.result_ignored) and unguarded(link, "lock")
                    for link in links
                )
            case "partial_write_possible":
                effects = [
                    link
                    for link in links
                    if link.side == "head"
                    and (link.writes or link.kind in ("publish", "request"))
                    and unguarded(link, "transaction")
                ]
                return lost("transaction") or len(effects) > 1
            case "change_untested":
                return any(
                    fact.kind == "function" and fact.reached_by_tests is False for fact in entities
                )
            case "rollout_order_matters":
                sources = {getattr(fact, "source", None) for fact in cited} - {None}
                return bool(len(sources) > 1 or topics or settings)
        return False

    def repeats(self, concern: str, anchor: str) -> bool:
        """Whether a deterministic rule already reports this problem at this place."""
        notebook = self._notebook
        return any(
            candidate.rule in SAME_PROBLEM[concern] and anchor in notebook.candidate_facts[alias]
            for alias, candidate in notebook.candidates.items()
        )

    # --- refutations ----------------------------------------------------------------

    def refutes(self, sealed: Sealed, claim: str, cited: Iterable[str], check: Check) -> bool:
        """Whether the counter-facts of a refutation answer this kind of claim."""
        facts = {fact.id: fact for fact in sealed.dossier.facts}
        cited = set(cited)
        counters = [facts[alias] for alias in check.counter_facts if alias not in cited]
        item = [facts[alias] for alias in cited]
        match check.reason:
            case "protected_elsewhere":
                return claim in PROTECTION and any(
                    isinstance(fact, EntityFact)
                    and fact.side == "head"
                    and "authorization" in fact.traits
                    and fact.language in ENFORCED_ANYWHERE
                    and self._calls(item, fact)
                    for fact in counters
                )
            case "handled_elsewhere":
                trait = GUARDS.get(claim)
                return trait is not None and any(
                    isinstance(fact, EntityFact)
                    and fact.side == "head"
                    and trait in fact.traits
                    and (self._calls(item, fact) or self._guards(item, fact, trait))
                    for fact in counters
                )
            case "covered_by_tests":
                return claim in COVERAGE and any(
                    self._tests(item, fact, facts) for fact in counters
                )
            case "present_before":
                return any(self._before(claim, item, fact, facts) for fact in counters)
            case "consumer_updated":
                return claim in CONSUMERS and any(
                    isinstance(fact, EntityFact)
                    and fact.side == "head"
                    and self._changed(fact)
                    and _distance(fact.id, cited, facts) <= 2
                    for fact in counters
                )
        return False

    def _key(self, fact: AnyFact) -> tuple[str, str] | None:
        """Source and entity key of a head entity."""
        key = self._notebook.aliases.key(fact.id)
        if isinstance(key, tuple) and key[0] == "entity" and key[2] == "head":
            return key[1], key[3]
        return None

    def _functions(self, item: list[AnyFact]) -> list[tuple[str, str]]:
        """The functions a claim is about. What they merely call or are called by is context."""
        world = self._notebook.comparison.head
        found = []
        for fact in [fact for fact in item if self._changed(fact)] or item:
            key = self._key(fact)
            if key is None or not isinstance(fact, EntityFact) or fact.test:
                continue
            entity = world.graphs[key[0]].entities[key[1]]
            if entity.kind == "endpoint":
                if served := self._notebook.handler(world, key[0], entity):
                    found.append(served)
            elif entity.kind == "function":
                found.append(key)
        return found

    def _calls(self, item: list[AnyFact], other: AnyFact) -> bool:
        """Whether the claimed code itself runs ``other``, directly or one step away."""
        world, target = self._notebook.comparison.head, self._key(other)
        frontier = self._functions(item)
        for _ in range(DEPTH):
            frontier = [
                (resolution.source, key)
                for source, name in frontier
                for _, resolution in world.outgoing.get((source, name), [])
                if resolution.status == "resolved"
                for key in resolution.targets
            ]
            if target in frontier:
                return True
        return False

    def _guards(self, item: list[AnyFact], other: AnyFact, trait: str) -> bool:
        """Whether every known way into the claimed code has the safeguard."""
        world, guard = self._notebook.comparison.head, self._key(other)
        functions = [key for key in self._functions(item) if key != guard]
        return bool(functions) and all(self._covered(world, key, trait, DEPTH) for key in functions)

    def _covered(self, world: World, key: tuple[str, str], trait: str, depth: int) -> bool:
        sites = [
            site
            for site in world.callers.get(key, [])
            if not world.graphs[site.source].is_test(site.reference.origin)
        ]
        if not sites or not depth:
            return False
        return all(
            trait in world.graphs[site.source].entities[site.reference.origin].traits
            or self._covered(world, (site.source, site.reference.origin), trait, depth - 1)
            for site in sites
        )

    def _tests(self, item: list[AnyFact], fact: AnyFact, facts: dict[str, AnyFact]) -> bool:
        """A test that reaches the claimed code through links we are sure about."""
        if isinstance(fact, LinkFact):
            fact = facts[fact.origin]
        if not isinstance(fact, EntityFact) or not fact.test or fact.side != "head":
            return False
        world, start = self._notebook.comparison.head, self._key(fact)
        wanted = set(self._functions(item))
        frontier = [start] if start else []
        for _ in range(4):
            frontier = [
                (resolution.source, key)
                for at in frontier
                for _, resolution in world.outgoing.get(at, [])
                if resolution.status == "resolved" and resolution.quality != "inferred"
                for key in resolution.targets
            ]
            if wanted & set(frontier):
                return True
        return False

    def _before(
        self, claim: str, item: list[AnyFact], fact: AnyFact, facts: dict[str, AnyFact]
    ) -> bool:
        """The same weakness on the base side. Rules never report those themselves."""
        if getattr(fact, "side", "head") != "base":
            return False
        if claim == "failure_unhandled" and isinstance(fact, LinkFact):
            origin = facts[fact.origin]
            return (
                isinstance(origin, EntityFact)
                and "error_handling" not in origin.traits
                and any(
                    isinstance(link, LinkFact)
                    and (link.kind, link.name) == (fact.kind, fact.name)
                    and getattr(facts[link.origin], "other_side", None) == origin.id
                    for link in item
                )
            )
        if not isinstance(fact, EntityFact):
            return False
        later = next((x for x in item if getattr(x, "other_side", None) == fact.id), None)
        if later is None:
            return False
        if claim == "protection_weakened":
            return fact.kind == "endpoint" and fact.protection != "required"
        if claim in ("unsafe_interleaving", "partial_write_possible"):
            # One write without a transaction is harmless, so a second one is a new problem.
            return GUARDS[claim] not in fact.traits and 0 < self._effects(
                claim, later.id
            ) <= self._effects(claim, fact.id)
        return False

    def _effects(self, claim: str, alias: str) -> int:
        """How many operations in a function could take part in the problem."""
        key = self._notebook.aliases.key(alias)
        if not isinstance(key, tuple) or key[0] != "entity":
            return 0
        _, source, side, name = key
        comparison = self._notebook.comparison
        world = comparison.base if side == "base" else comparison.head
        return sum(
            item.write or item.kind in ("publish", "request")
            if claim == "partial_write_possible"
            else item.write or item.awaited or item.dropped
            for item, _ in world.outgoing.get((source, name), [])
        )


def _neighbours(facts: dict[str, AnyFact], within: bool) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for fact in facts.values():
        for other in references(fact):
            if not within and isinstance(fact, EntityFact) and other == fact.within:
                continue
            found[fact.id].add(other)
            found[other].add(fact.id)
    return found


def _connected(cited: list[str], facts: dict[str, AnyFact]) -> bool:
    """One argument: every cited fact leads to the others with at most one step between.

    Sharing a type is only a connection when that type is cited as well. Otherwise any
    two methods of a large class would support each other.
    """
    near = _neighbours(facts, within=False)
    wanted = {alias for alias in cited if facts[alias].type != "signal"}
    for alias in wanted:
        fact = facts[alias]
        if isinstance(fact, EntityFact) and fact.within in wanted:
            near[alias].add(fact.within)
            near[fact.within].add(alias)
    if not wanted:
        return False
    seen = {next(iter(wanted))}
    frontier = list(seen)
    while frontier:
        alias = frontier.pop()
        around = near[alias] | {item for step in near[alias] for item in near[step]}
        fresh = (around & wanted) - seen
        seen |= fresh
        frontier += fresh
    return seen == wanted


def _distance(alias: str, targets: set[str], facts: dict[str, AnyFact]) -> int:
    near = _neighbours(facts, within=False)
    seen, frontier = {alias}, {alias}
    for steps in range(6):
        if frontier & targets:
            return steps
        frontier = {item for step in frontier for item in near[step]} - seen
        seen |= frontier
    return 6

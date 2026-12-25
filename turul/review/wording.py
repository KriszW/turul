"""All text that people read about a problem. It is written here and never by a model."""

from __future__ import annotations

from typing import NamedTuple

from ..contracts import Category, Evidence, Severity
from ..intelligence.rules import Atom

ORDER: tuple[Severity, ...] = ("critical", "high", "medium", "low")


class Concern(NamedTuple):
    category: Category
    # A model may rate a problem lower than this, but not higher.
    worst: Severity
    title: str
    explanation: str
    verify: str


CONCERNS: dict[str, Concern] = {
    "behaviour_change_reaches_callers": Concern(
        "compatibility",
        "high",
        "{symbol} behaves differently for the code that calls it",
        "This change alters what {symbol} in {owner} does while the cited code still relies on "
        "it. Nothing in the examined facts shows that this code was adapted.",
        "Run the tests of the cited callers against the new version of {symbol}.",
    ),
    "contract_meaning_changed": Concern(
        "contracts",
        "high",
        "{symbol} may mean something else to its consumers",
        "This change alters {symbol} in {owner}, which is part of what other services see. "
        "Consumers can keep working and still misread it.",
        "Compare what the cited consumers expect with what the new version of {owner} produces.",
    ),
    "protection_weakened": Concern(
        "security",
        "critical",
        "{symbol} may be reachable without the protection it needs",
        "The cited facts show a way to {symbol} in {owner} on which no authorization is visible.",
        "Call the cited endpoint without credentials and as a user who should not have access.",
    ),
    "failure_unhandled": Concern(
        "reliability",
        "high",
        "A failure in {symbol} is not handled",
        "{symbol} in {owner} depends on the cited operation, which can fail. No handling is "
        "visible in it or in all of the code that calls it.",
        "Make the cited operation fail and check what the caller of {symbol} sees.",
    ),
    "unsafe_interleaving": Concern(
        "concurrency",
        "high",
        "Concurrent runs of {symbol} may interfere with each other",
        "{symbol} in {owner} works on state across a point where other work can run, and no "
        "lock is visible around it.",
        "Run {symbol} twice at the same time on the same data and compare the outcome.",
    ),
    "partial_write_possible": Concern(
        "data",
        "high",
        "{symbol} can stop halfway and leave partial data",
        "{symbol} in {owner} has several effects that belong together, and no transaction is "
        "visible around them.",
        "Make the second cited effect fail and check whether the first one is undone.",
    ),
    "change_untested": Concern(
        "tests",
        "medium",
        "No known test reaches the changed {symbol}",
        "The behaviour of {symbol} in {owner} changes, and no test is known to run it, neither "
        "directly nor through other code.",
        "Add a test that fails with the old behaviour of {symbol}, or name the one that covers it.",
    ),
    "rollout_order_matters": Concern(
        "deployment",
        "high",
        "{symbol} depends on the order of deployment",
        "The cited facts belong to parts that are deployed separately. While only one of them is "
        "updated, {symbol} in {owner} may not work.",
        "Deploy the cited parts one at a time in a test environment, in both orders.",
    ),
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


def note(atom: Atom) -> str:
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
    if atom.kind in USES and atom.kind not in ("field", "type"):
        return {"call": "called here", "read": "read here"}.get(atom.kind, "referred to here")
    return "related"


def evidence(atom: Atom, revisions: dict[tuple[str, str], str]) -> Evidence:
    return Evidence(
        role=atom.role,
        side=atom.side,
        source=atom.source,
        revision=revisions[(atom.source, atom.side)],
        path=atom.path,
        line=max(1, atom.line),
        end_line=max(1, atom.line, atom.end_line),
        symbol=atom.name,
        entity=atom.entity,
        note=note(atom),
    )


def capped(severity: Severity, worst: Severity) -> Severity:
    return max(severity, worst, key=ORDER.index)

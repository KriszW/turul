"""Everything a model may receive or answer, as a closed vocabulary.

A dossier describes engineering facts with fixed words, small numbers and aliases
such as ``f12``. Names, paths, source text, ticket text and logs have no field to go
into. ``seal`` checks that again on the serialized form, and the inference gateway
accepts nothing that has not been sealed.
"""

from __future__ import annotations

import json
import re
import types
import typing
from collections.abc import Hashable, Iterator
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, StringConstraints

from ..contracts import Category, Contract, Rollout, Severity, Signal
from ..errors import PrivacyViolation
from .tokenizer import contains_sensitive


def _alias(prefix: str) -> Any:
    return Annotated[str, StringConstraints(pattern=rf"^{prefix}[1-9]\d{{0,5}}$")]


SourceId = _alias("s")
FactId = _alias("f")
NameId = _alias("m")
CandidateId = _alias("c")
HypothesisId = _alias("h")
ItemId = Annotated[str, StringConstraints(pattern=r"^[ch][1-9]\d{0,5}$")]
Number = Annotated[int, Field(ge=0, le=10_000)]

Side = Literal["base", "head"]
Changed = Literal["added", "removed", "changed", "unchanged"]
Language = Literal["csharp", "typescript", "javascript", "python", "java", "go"]
Trait = Literal[
    "async",
    "authorization",
    "anonymous",
    "transaction",
    "lock",
    "error_handling",
    "cancellation",
    "abstract",
    "static",
    "record",
    "validated",
]
Aspect = Literal[
    "signature", "type", "wire_name", "value", "behaviour", "bases", "traits", "visibility"
]
ValueClass = Literal["string", "number", "boolean", "date", "list"]
Concern = Literal[
    "behaviour_change_reaches_callers",
    "contract_meaning_changed",
    "protection_weakened",
    "failure_unhandled",
    "unsafe_interleaving",
    "partial_write_possible",
    "change_untested",
    "rollout_order_matters",
]


class SourceFact(Contract):
    id: SourceId
    role: Literal["primary", "related"]
    changed: bool


class EntityFact(Contract):
    type: Literal["entity"]
    id: FactId
    source: SourceId
    side: Side
    kind: Literal["module", "type", "function", "field", "variable", "endpoint"]
    language: Language
    name: NameId
    change: Changed
    aspects: list[Aspect] = Field(default_factory=list)
    traits: list[Trait] = Field(default_factory=list)
    lost: list[Trait] = Field(default_factory=list)
    gained: list[Trait] = Field(default_factory=list)
    public: bool = False
    test: bool = False
    reached_by_tests: bool | None = None
    within: FactId | None = None
    other_side: FactId | None = None
    parameters: Number | None = None
    required: Number | None = None
    value: ValueClass | None = None
    optional: bool = False
    callers: Number = 0
    protection: Literal["required", "explicitly_public", "none_visible"] | None = None


class LinkFact(Contract):
    type: Literal["link"]
    id: FactId
    source: SourceId
    side: Side
    kind: Literal[
        "call", "construct", "read", "use", "publish", "subscribe", "request", "handles", "extends"
    ]
    origin: FactId
    target: FactId | None = None
    name: NameId | None = None
    resolution: Literal["exact", "declared", "inferred", "missing", "unknown"]
    change: Changed
    awaited: bool = False
    result_ignored: bool = False
    writes: bool = False
    arguments: Number | None = None


class TopicFact(Contract):
    type: Literal["topic"]
    id: FactId
    side: Side
    name: NameId
    publishers: list[FactId]
    subscribers: list[FactId]
    sent: list[NameId]
    read: list[NameId]
    sent_is_complete: bool
    change: Changed


class SettingFact(Contract):
    type: Literal["setting"]
    id: FactId
    source: SourceId
    name: NameId
    used_by: FactId
    has_default: bool
    configured: Literal["yes", "no", "unknown"]


class SignalFact(Contract):
    type: Literal["signal"]
    id: FactId
    source: SourceId | None = None
    signal: Signal


AnyFact = Annotated[
    EntityFact | LinkFact | TopicFact | SettingFact | SignalFact, Field(discriminator="type")
]


class CandidateItem(Contract):
    id: CandidateId
    rule: str
    strength: Literal["proven", "indicated"]
    severity: Severity
    facts: list[FactId]
    rollouts: list[Rollout]


class HypothesisItem(Contract):
    id: HypothesisId
    concern: Concern
    severity: Severity
    facts: list[FactId]


class Dossier(Contract):
    format: Literal["turul.dossier/1"] = "turul.dossier/1"
    stage: Literal["review", "verify"]
    focus: Category
    sources: list[SourceFact]
    facts: list[AnyFact]
    candidates: list[CandidateItem] = Field(default_factory=list)
    hypotheses: list[HypothesisItem] = Field(default_factory=list)


# --- answers ------------------------------------------------------------------


ReviewReason = Literal[
    "consequence_follows",
    "consumer_affected",
    "consumer_not_affected",
    "guarded_elsewhere",
    "deliberate_replacement",
    "evidence_insufficient",
]
VerifyReason = Literal[
    "no_counter_evidence",
    "protected_elsewhere",
    "handled_elsewhere",
    "covered_by_tests",
    "present_before",
    "consumer_updated",
    "evidence_insufficient",
]


class CandidateAssessment(Contract):
    candidate: CandidateId
    verdict: Literal["supported", "unsupported", "uncertain"]
    reason: ReviewReason
    facts: list[FactId]


class ProposedHypothesis(Contract):
    concern: Concern
    severity: Severity
    facts: list[FactId]


class ReviewAnswer(Contract):
    assessments: list[CandidateAssessment]
    hypotheses: list[ProposedHypothesis]


class Check(Contract):
    item: ItemId
    verdict: Literal["stands", "refuted", "undetermined"]
    reason: VerifyReason
    counter_facts: list[FactId]


class VerifyAnswer(Contract):
    checks: list[Check]


# --- sealing --------------------------------------------------------------------


class Aliases:
    """Review-scoped names. The mapping lives in worker memory and is never stored."""

    def __init__(self) -> None:
        self._issued: dict[tuple[str, Hashable], str] = {}
        self._keys: dict[str, Hashable] = {}
        self._counts: dict[str, int] = {}

    def issue(self, prefix: str, key: Hashable) -> str:
        known = self._issued.get((prefix, key))
        if known:
            return known
        self._counts[prefix] = self._counts.get(prefix, 0) + 1
        alias = f"{prefix}{self._counts[prefix]}"
        self._issued[(prefix, key)] = alias
        self._keys[alias] = key
        return alias

    def __contains__(self, alias: str) -> bool:
        return alias in self._keys

    def key(self, alias: str) -> Hashable:
        return self._keys[alias]


def _closed_words(model: type[BaseModel]) -> tuple[set[str], set[str]]:
    """Every field name and literal value reachable from a contract."""
    fields: set[str] = set()
    words: set[str] = set()
    seen: set[Any] = set()

    def visit(kind: Any) -> None:
        if typing.get_origin(kind) is Literal:
            words.update(typing.get_args(kind))
        elif typing.get_origin(kind) in (list, Annotated, Union, types.UnionType):
            for part in typing.get_args(kind):
                visit(part)
        elif isinstance(kind, type) and issubclass(kind, BaseModel) and kind not in seen:
            seen.add(kind)
            for name, item in kind.model_fields.items():
                fields.add(name)
                visit(item.annotation)

    visit(model)
    return fields, words


FIELDS, WORDS = _closed_words(Dossier)
_ALIAS = re.compile(r"[sfmch][1-9]\d{0,5}")
_KEY = object()


class Sealed:
    """A payload that passed the boundary. Only ``seal`` can create one."""

    __slots__ = ("aliases", "dossier", "text")
    aliases: Aliases
    dossier: Dossier
    text: str

    def __init__(self, key: object, dossier: Dossier, text: str, aliases: Aliases):
        if key is not _KEY:
            raise PrivacyViolation("a model payload was not produced by the privacy boundary")
        object.__setattr__(self, "dossier", dossier)
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "aliases", aliases)

    def __setattr__(self, name: str, value: object) -> None:
        raise PrivacyViolation("a sealed payload cannot be changed")

    def __reduce__(self) -> str:
        raise PrivacyViolation("a sealed payload cannot be stored")


def _leaves(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        if not set(value) <= FIELDS:
            raise PrivacyViolation("a model payload has a field outside the vocabulary")
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def seal(dossier: Dossier, aliases: Aliases, rules: frozenset[str]) -> Sealed:
    """Serialize a dossier, or refuse if any part of it is not a known word or alias."""
    # Defaults are omitted. The prompt says that a missing field means none, no or unknown.
    try:
        body = dossier.model_dump(mode="json", exclude_defaults=True, warnings="error")
    except ValueError:
        # The original message quotes the offending value.
        raise PrivacyViolation("a model payload does not match its contract") from None
    allowed = WORDS | rules
    for leaf in _leaves(body):
        if leaf is None or isinstance(leaf, bool):
            continue
        if isinstance(leaf, int) and 0 <= leaf <= 10_000:
            continue
        if isinstance(leaf, str) and (
            leaf in allowed or (_ALIAS.fullmatch(leaf) and leaf in aliases)
        ):
            continue
        raise PrivacyViolation("a model payload has a value outside the vocabulary")
    text = json.dumps(body, separators=(",", ":"))
    if contains_sensitive(text):
        raise PrivacyViolation("a model payload looks like it contains sensitive data")
    return Sealed(_KEY, dossier, text, aliases)

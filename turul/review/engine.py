"""Runs the review passes and decides what each piece of evidence amounts to.

Models assess and challenge. They never decide alone: a proven fact stays a finding
however they vote, and nothing they propose becomes one unless its citations hold.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from ..contracts import (
    AgentEvidence,
    AgentFinding,
    AgentSource,
    Assessment,
    Category,
    Confidence,
    Fact,
    Finding,
    PassReport,
    Severity,
)
from ..inference import Answer, Gateway, ModelError
from ..intelligence.rules import RULES, Atom, Candidate, Comparison
from ..privacy import Dossier, ReviewAnswer, Sealed, VerifyAnswer, seal
from ..privacy.dossier import HypothesisItem
from .evidence import FOCUSES, Notebook, references
from .judge import Judge
from .wording import CONCERNS, ORDER, capped, evidence

PARALLEL = 4


@dataclass(slots=True)
class Claim:
    """One possible problem and what every model said about it."""

    alias: str
    facts: list[str]
    candidate: Candidate | None = None
    concern: str = ""
    anchor: str = ""
    severity: Severity = "low"
    assessments: list[Assessment] = field(default_factory=list)
    refuted: bool = False

    @property
    def name(self) -> str:
        return self.candidate.rule if self.candidate else self.concern

    @property
    def category(self) -> Category:
        return self.candidate.category if self.candidate else CONCERNS[self.concern].category

    def verdicts(self, phase: str) -> list[str]:
        return [item.verdict for item in self.assessments if item.phase == phase]


@dataclass(slots=True)
class Outcome:
    findings: list[Finding]
    dismissed: list[Finding]
    signals: list[Finding]
    passes: list[PassReport]
    evidence: AgentEvidence
    notebook: Notebook


class Engine:
    def __init__(self, gateway: Gateway | None, reviewers: list[str], verifier: str | None):
        self._gateway = gateway
        self._reviewers = reviewers
        self._verifier = verifier

    def review(self, comparison: Comparison, context: Iterable[Fact] = ()) -> Outcome:
        facts = list(context)
        notebook = Notebook(comparison, facts)
        plan = notebook.plan(comparison.candidates(facts))
        claims = {
            alias: Claim(
                alias,
                notebook.candidate_facts[alias],
                candidate,
                severity=candidate.severity or "low",
            )
            for alias, candidate in notebook.candidates.items()
        }
        passes: list[PassReport] = []
        if self._reviewers:
            self._review(notebook, plan, claims, passes)
        if self._verifier:
            self._verify(notebook, claims, passes)
        return self._outcome(notebook, claims, passes)

    # --- passes ---------------------------------------------------------------------

    def _ask(self, work: list[tuple[str, Sealed]]) -> list[Answer | ModelError]:
        """Ask in parallel. A model failure is an answer, anything else ends the review."""
        assert self._gateway
        gateway = self._gateway

        def one(item: tuple[str, Sealed]) -> Answer | ModelError:
            try:
                return gateway.ask(*item)
            except ModelError as error:
                return error

        pool = ThreadPoolExecutor(PARALLEL, thread_name_prefix="turul-pass")
        try:
            return list(pool.map(one, work))
        finally:
            # A call that is already under way settles its own usage record.
            pool.shutdown(wait=False, cancel_futures=True)

    def _review(
        self,
        notebook: Notebook,
        plan: dict[Category, list[Sealed]],
        claims: dict[str, Claim],
        passes: list[PassReport],
    ) -> None:
        judge = Judge(notebook)
        work = [
            (model, focus, sealed)
            for model in self._reviewers
            for focus in FOCUSES
            for sealed in plan.get(focus, [])
        ]
        answers = self._ask([(model, sealed) for model, _, sealed in work])
        results: dict[tuple[str, Category], list[Answer | ModelError]] = defaultdict(list)
        proposed: dict[tuple[str, str], Claim] = {}
        for (model, focus, sealed), answer in zip(work, answers, strict=True):
            refused = 0
            if isinstance(answer, Answer):
                assert isinstance(answer.value, ReviewAnswer)
                for item in answer.value.assessments:
                    claims[item.candidate].assessments.append(
                        Assessment(
                            model=model, phase="review", verdict=item.verdict, reason=item.reason
                        )
                    )
                for new in answer.value.hypotheses:
                    anchor = judge.anchor(sealed, new)
                    if anchor is None:
                        refused += 1
                        continue
                    if judge.repeats(new.concern, anchor):
                        continue
                    claim = proposed.get((new.concern, anchor))
                    if claim is None:
                        alias = notebook.aliases.issue("h", (new.concern, anchor))
                        claim = Claim(alias, new.facts, concern=new.concern, anchor=anchor)
                        proposed[(new.concern, anchor)] = claims[alias] = claim
                    severity = capped(new.severity, CONCERNS[new.concern].worst)
                    claim.severity = min(claim.severity, severity, key=ORDER.index)
                    if model not in [item.model for item in claim.assessments]:
                        claim.assessments.append(
                            Assessment(
                                model=model, phase="review", verdict="supported", reason="proposed"
                            )
                        )
                answer = replace(answer, discarded=answer.discarded + refused)
            results[(model, focus)].append(answer)
        for model in self._reviewers:
            passes += [
                _report("review", focus, model, results[(model, focus)]) for focus in FOCUSES
            ]

    def _verify(
        self, notebook: Notebook, claims: dict[str, Claim], passes: list[PassReport]
    ) -> None:
        assert self._verifier
        by_focus: dict[Category, list[Claim]] = defaultdict(list)
        for claim in claims.values():
            by_focus[claim.category].append(claim)
        work = [
            (focus, sealed)
            for focus in FOCUSES
            if focus in by_focus
            for sealed in notebook.verification(
                focus,
                [claim.alias for claim in by_focus[focus] if claim.candidate],
                [
                    HypothesisItem(
                        id=claim.alias,
                        concern=claim.concern,  # type: ignore[arg-type]
                        severity=claim.severity,
                        facts=claim.facts,
                    )
                    for claim in by_focus[focus]
                    if not claim.candidate
                ],
            )
        ]
        judge = Judge(notebook)
        answers = self._ask([(self._verifier, sealed) for _, sealed in work])
        results: dict[Category, list[Answer | ModelError]] = defaultdict(list)
        for (focus, sealed), answer in zip(work, answers, strict=True):
            refused = 0
            if isinstance(answer, Answer):
                assert isinstance(answer.value, VerifyAnswer)
                for check in answer.value.checks:
                    claim = claims[check.item]
                    verdict, reason = check.verdict, str(check.reason)
                    if verdict == "refuted":
                        claim.refuted = judge.refutes(sealed, claim.name, claim.facts, check)
                        if not claim.refuted:
                            refused += 1
                            verdict, reason = "undetermined", "refutation_not_supported"
                    claim.assessments.append(
                        Assessment(
                            model=self._verifier, phase="verify", verdict=verdict, reason=reason
                        )
                    )
                answer = replace(answer, discarded=answer.discarded + refused)
            results[focus].append(answer)
        passes += [_report("verify", focus, self._verifier, results[focus]) for focus in FOCUSES]

    # --- outcome --------------------------------------------------------------------

    def _place(self, claim: Claim) -> str:
        votes, checks = claim.verdicts("review"), claim.verdicts("verify")
        stands = "stands" in checks
        against = bool(votes) and all(vote == "unsupported" for vote in votes)
        if claim.candidate is None:
            return "dismissed" if claim.refuted else "findings" if stands else "signals"
        if claim.candidate.strength == "proven":
            return "findings"
        if claim.refuted or (against and not stands):
            return "dismissed"
        supported = "supported" in votes or (not self._reviewers and stands)
        divided = "unsupported" in votes
        return "findings" if supported and (stands or not divided) else "signals"

    @staticmethod
    def _confidence(claim: Claim, disputed: bool) -> Confidence:
        if claim.candidate and claim.candidate.strength == "proven":
            return "medium" if disputed else "high"
        return "medium" if "stands" in claim.verdicts("verify") else "low"

    def _outcome(
        self, notebook: Notebook, claims: dict[str, Claim], passes: list[PassReport]
    ) -> Outcome:
        placed: dict[str, list[tuple[Finding, Claim]]] = defaultdict(list)
        revisions = {
            (name, side): graph.revision
            for name, pair in notebook.comparison.pairs.items()
            for side, graph in zip(("base", "head"), pair, strict=True)
        }
        for claim in claims.values():
            votes = claim.verdicts("review")
            proven = claim.candidate is not None and claim.candidate.strength == "proven"
            disputed = proven and (
                claim.refuted or (bool(votes) and all(vote == "unsupported" for vote in votes))
            )
            confidence = self._confidence(claim, disputed)
            finding = (
                _candidate_finding(claim, revisions, disputed, confidence)
                if claim.candidate
                else _hypothesis_finding(claim, notebook, revisions, confidence)
            )
            placed[self._place(claim)].append((finding, claim))
        for items in placed.values():
            items.sort(key=lambda item: (ORDER.index(item[0].severity), item[0].fingerprint))
        return Outcome(
            findings=[finding for finding, _ in placed["findings"]],
            dismissed=[finding for finding, _ in placed["dismissed"]],
            signals=[finding for finding, _ in placed["signals"]],
            passes=passes,
            evidence=_agent_evidence(notebook, placed["findings"]),
            notebook=notebook,
        )


def _report(
    phase: str, focus: Category, model: str, answers: list[Answer | ModelError]
) -> PassReport:
    failed = [item for item in answers if isinstance(item, ModelError)]
    discarded = sum(item.discarded for item in answers if isinstance(item, Answer))
    if not answers:
        status, detail = "skipped", "nothing in this change to examine"
    elif failed:
        status, detail = "failed", failed[0].message
        if len(answers) > 1:
            detail = f"{len(failed)} of {len(answers)} parts failed: {detail}"
    else:
        status, detail = "completed", ""
        if discarded:
            detail = f"{discarded} unsupported claim{'s' * (discarded != 1)} ignored"
    return PassReport(phase=phase, name=focus, model=model, status=status, detail=detail)  # type: ignore[arg-type]


def _candidate_finding(
    claim: Claim, revisions: dict[tuple[str, str], str], disputed: bool, confidence: Confidence
) -> Finding:
    candidate = claim.candidate
    assert candidate
    rule = RULES[candidate.rule]
    # Routes may contain {}, so values are inserted and never formatted again.
    return Finding(
        fingerprint=candidate.fingerprint,
        rule=candidate.rule,
        category=rule.category,
        severity=claim.severity,
        confidence=confidence,
        basis="deterministic",
        disputed=disputed,
        title=rule.title.format(**candidate.params),
        explanation=rule.explanation.format(**candidate.params),
        how_to_verify=rule.verify.format(**candidate.params),
        rollout=candidate.rollouts,
        evidence=[evidence(atom, revisions) for atom in candidate.atoms],
        assessments=claim.assessments,
    )


def _hypothesis_finding(
    claim: Claim,
    notebook: Notebook,
    revisions: dict[tuple[str, str], str],
    confidence: Confidence,
) -> Finding:
    concern = CONCERNS[claim.concern]
    about = notebook.atoms[claim.anchor]
    values = {"symbol": about.name, "owner": about.source}
    atoms: list[Atom] = [replace(about, role="change")]
    for alias in claim.facts:
        if atom := notebook.atoms.get(alias):
            changed = getattr(notebook.facts[alias], "change", "unchanged") != "unchanged"
            atoms.append(replace(atom, role="change" if changed else "context"))
    identity = repr((claim.concern, about.source, about.entity))
    return Finding(
        fingerprint=hashlib.sha256(identity.encode()).hexdigest()[:20],
        rule=claim.concern,
        category=concern.category,
        severity=claim.severity,
        confidence=confidence,
        basis="model",
        title=concern.title.format(**values),
        explanation=concern.explanation.format(**values),
        how_to_verify=concern.verify.format(**values),
        rollout=["combined"],
        evidence=[evidence(atom, revisions) for atom in dict.fromkeys(atoms)],
        assessments=claim.assessments,
    )


def _agent_evidence(notebook: Notebook, findings: list[tuple[Finding, Claim]]) -> AgentEvidence:
    """What another agent may read. It passes the same boundary as a model payload."""
    found: dict[str, None] = {}
    queue = [alias for _, claim in findings for alias in claim.facts]
    while queue:
        alias = queue.pop(0)
        if alias not in found:
            found[alias] = None
            queue += references(notebook.facts[alias])
    sealed = seal(
        Dossier(
            stage="review",
            focus="compatibility",
            sources=notebook.sources(),
            facts=[notebook.facts[alias] for alias in found],
        ),
        notebook.aliases,
        frozenset(RULES),
    )
    body = json.loads(sealed.text)
    return AgentEvidence(
        sources=[AgentSource.model_validate(item) for item in body["sources"]],
        findings=[
            AgentFinding(
                finding=f"n{number}",
                rule=finding.rule,
                category=finding.category,
                severity=finding.severity,
                confidence=finding.confidence,
                basis=finding.basis,
                disputed=finding.disputed,
                rollout=finding.rollout,
                facts=claim.facts,
            )
            for number, (finding, claim) in enumerate(findings, 1)
        ],
        facts=body["facts"],
    )


__all__ = ["Engine", "Outcome"]

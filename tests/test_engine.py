"""What models may and may not decide about a review."""

import json
import threading
from datetime import UTC, datetime

import pytest

from lab.simulator.systems import CANARIES
from turul.contracts import Fact
from turul.errors import PrivacyViolation, TurulError
from turul.inference import Answer, ModelError
from turul.intelligence.rules import RULES
from turul.privacy import ReviewAnswer, VerifyAnswer
from turul.privacy.dossier import CandidateAssessment, Check, ProposedHypothesis
from turul.review.engine import Engine
from turul.review.wording import CONCERNS, capped

from .graphs import comparison
from .models import Recorder, claude, copilot, gateway
from .test_rules import shop, workload


class Script:
    """A gateway with scripted votes. Each model has one vote for everything it is asked."""

    def __init__(self, propose=(), **votes):
        self.votes, self.propose, self.asked = votes, propose, []

    def ask(self, name, sealed):
        self.asked.append((name, sealed.dossier.stage, sealed.dossier.focus))
        vote = self.votes[name]
        if isinstance(vote, Exception):
            raise vote
        dossier = sealed.dossier
        if dossier.stage == "review":
            assessments = [
                CandidateAssessment(
                    candidate=item.id, verdict=vote, reason="consequence_follows", facts=[]
                )
                for item in dossier.candidates
                if vote != "silent"
            ]
            hypotheses = [
                ProposedHypothesis(concern=concern, severity=severity, facts=[fact.id])
                for concern, severity in self.propose
                for fact in dossier.facts
                if fact.type == "entity" and fact.kind == "function" and fact.change == "changed"
                if fact.side == "head"
            ]
            return Answer(ReviewAnswer(assessments=assessments, hypotheses=hypotheses), 0)
        reason, counter = "no_counter_evidence", []
        if vote == "refuted":
            # The rule's own problem is claimed to be handled by another function.
            reason = "handled_elsewhere"
            counter = [
                f.id for f in dossier.facts if f.type == "entity" and "transaction" in f.traits
            ]
        checks = [
            Check(item=item.id, verdict=vote, reason=reason, counter_facts=counter)
            for item in [*dossier.candidates, *dossier.hypotheses]
        ]
        return Answer(VerifyAnswer(checks=checks), 0)


def rules(findings):
    return [item.rule for item in findings]


def place(outcome, rule):
    return next(
        name
        for name in ("findings", "dismissed", "signals")
        if rule in rules(getattr(outcome, name))
    )


def review(change, script, reviewers, verifier="v"):
    return Engine(script, reviewers, verifier).review(shop("orders", orders=change))


# --- deterministic evidence -------------------------------------------------------------


def test_without_models_proven_problems_are_findings_and_indications_are_not():
    outcome = Engine(None, [], None).review(shop("orders", orders=106))
    assert rules(outcome.findings) == ["tests_removed"]
    assert rules(outcome.signals) == ["transaction_removed"]
    assert outcome.passes == []


@pytest.mark.parametrize("vote", ["unsupported", "uncertain", "silent", ModelError("down")])
def test_no_vote_removes_a_proven_problem(vote):
    outcome = review(102, Script(a=vote, b=vote, v="stands"), ["a", "b"])
    [finding] = outcome.findings
    assert (finding.rule, finding.severity) == ("authorization_removed", "critical")
    assert finding.disputed is (vote == "unsupported")
    assert finding.confidence == ("medium" if finding.disputed else "high")


@pytest.mark.parametrize(
    ("votes", "check", "expected", "confidence"),
    [
        (("supported", "supported"), "stands", "findings", "medium"),
        (("supported", "supported"), "undetermined", "findings", "low"),
        (("supported", "unsupported"), "stands", "findings", "medium"),
        (("supported", "unsupported"), "undetermined", "signals", "low"),
        (("uncertain", "supported"), "undetermined", "findings", "low"),
        (("uncertain", "unsupported"), "undetermined", "signals", "low"),
        (("unsupported", "unsupported"), "undetermined", "dismissed", "low"),
        (("unsupported", "unsupported"), "stands", "signals", "medium"),
        (("supported", ModelError("down")), "stands", "findings", "medium"),
        ((ModelError("down"), ModelError("down")), "stands", "signals", "medium"),
    ],
)
def test_an_indicated_problem_needs_support(votes, check, expected, confidence):
    outcome = review(106, Script(a=votes[0], b=votes[1], v=check), ["a", "b"])
    assert place(outcome, "transaction_removed") == expected
    [finding] = [f for f in getattr(outcome, expected) if f.rule == "transaction_removed"]
    assert finding.confidence == confidence
    assert not finding.disputed


STORE = """
class Db:
    async def run(self, sql): pass

async def save(db: Db):
    async with db.begin():
        await db.run('insert into a values (1)')
        await db.run('insert into b values (1)')

async def middle(db: Db):
    await save(db)

async def outer(db: Db):
    async with db.begin():
        await middle(db)
"""
UNSAFE = """
async def nightly(db: Db):
    await middle(db)
"""


@pytest.mark.parametrize(("extra", "expected"), [("", "dismissed"), (UNSAFE, "findings")])
def test_a_refutation_counts_only_with_a_fact_that_answers_the_claim(extra, expected):
    # The direct caller has no transaction, so the rule reports this. One step further out
    # there is one, which only answers the claim if no other way in exists.
    plain = STORE.replace("async with db.begin():", "if db:", 1)
    compared = comparison(app=({"a.py": STORE + extra}, {"a.py": plain + extra}))
    outcome = Engine(Script(a="supported", v="refuted"), ["a"], "v").review(compared)
    assert place(outcome, "transaction_removed") == expected
    [finding] = getattr(outcome, expected)
    last = finding.assessments[-1]
    assert (last.verdict, last.reason) == (
        ("refuted", "handled_elsewhere")
        if expected == "dismissed"
        else ("undetermined", "refutation_not_supported")
    )


# --- problems that models propose --------------------------------------------------------


@pytest.mark.parametrize(
    ("check", "expected"), [("stands", "findings"), ("undetermined", "signals")]
)
def test_a_proposed_problem_must_survive_verification(check, expected):
    script = Script([("change_untested", "critical")], a="supported", v=check)
    outcome = review(102, script, ["a"])
    assert place(outcome, "change_untested") == expected
    [finding] = [f for f in getattr(outcome, expected) if f.rule == "change_untested"]
    assert finding.basis == "model"
    # Only the wording of this program is shown, and the severity is limited.
    assert finding.severity == "medium"
    assert finding.evidence[0].role == "change"
    assert finding.evidence[0].symbol in finding.title


def test_a_proposed_problem_without_a_verifier_stays_a_signal():
    script = Script([("change_untested", "low")], a="supported")
    outcome = review(102, script, ["a"], None)
    assert place(outcome, "change_untested") == "signals"


def test_two_models_that_propose_the_same_problem_agree_on_one():
    script = Script([("change_untested", "low")], a="supported", b="supported", v="stands")
    outcome = review(102, script, ["a", "b"])
    [finding] = [f for f in outcome.findings if f.rule == "change_untested"]
    assert [item.model for item in finding.assessments] == ["a", "b", "v"]


def test_a_proposal_that_repeats_a_rule_is_not_reported_twice():
    script = Script([("partial_write_possible", "high")], a="supported", v="stands")
    outcome = review(106, script, ["a"])
    assert "transaction_removed" in rules(outcome.findings)
    assert "partial_write_possible" not in rules(
        [*outcome.findings, *outcome.signals, *outcome.dismissed]
    )


def test_every_proposal_that_is_not_grounded_is_counted():
    script = Script([("rollout_order_matters", "high")], a="supported", v="stands")
    outcome = review(102, script, ["a"])
    assert rules(outcome.findings) == ["authorization_removed"]
    details = {item.name: item.detail for item in outcome.passes if item.phase == "review"}
    assert details["tests"] == "1 unsupported claim ignored"


def test_severity_limits():
    assert capped("critical", "medium") == "medium"
    assert capped("low", "high") == "low"
    assert all(
        "{" not in text.format(symbol="s", owner="o") for c in CONCERNS.values() for text in c[2:]
    )
    assert not set(CONCERNS) & set(RULES)


# --- failures ---------------------------------------------------------------------------


def test_a_failed_model_is_visible_and_does_not_hide_the_other():
    outcome = review(
        102, Script(a=ModelError("the model refused"), b="supported", v="stands"), ["a", "b"]
    )
    states = {(p.model, p.name): p.status for p in outcome.passes if p.phase == "review"}
    assert states[("a", "security")] == "failed"
    assert states[("b", "security")] == "completed"
    assert states[("b", "deployment")] == "skipped"
    assert len(states) == 16


@pytest.mark.parametrize("error", [PrivacyViolation("no"), TurulError("access was withdrawn")])
def test_every_other_error_ends_the_review(error):
    with pytest.raises(type(error)):
        review(106, Script(a=error, v="stands"), ["a"])


def test_passes_run_in_parallel():
    barrier = threading.Barrier(2, timeout=10)

    class Slow(Script):
        def ask(self, name, sealed):
            if sealed.dossier.stage == "review":
                barrier.wait()
            return super().ask(name, sealed)

    assert review(102, Slow(a="supported", v="stands"), ["a"]).findings


# --- with simulated models ----------------------------------------------------------------


@pytest.mark.parametrize("adapter", [claude, pytest.param(copilot, marks=pytest.mark.runtime)])
def test_a_whole_review(sim, adapter):
    usage = Recorder()
    models, _ = gateway({"primary": adapter(sim), "second": claude(sim)}, usage)
    outcome = Engine(models, ["primary"], "second").review(
        shop("orders", orders=104), [workload("orders", "OTHER")]
    )
    assert rules(outcome.findings) == ["config_missing"]
    [finding] = outcome.findings
    assert "PAYMENTS_URL" in finding.title
    assert {item.model for item in finding.assessments} == {"primary", "second"}
    assert {row["status"] for row in usage.rows} == {"completed"}
    assert {item.status for item in outcome.passes} == {"completed", "skipped"}


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("malformed", "failed"),
        ("refuse", "failed"),
        ("cut-off", "failed"),
        ("uncited", "completed"),
    ],
)
def test_misbehaving_models_never_change_what_is_proven(sim, mode, status):
    sim.model["mode"] = mode
    models, _ = gateway({"primary": claude(sim), "second": claude(sim)}, Recorder())
    outcome = Engine(models, ["primary"], "second").review(shop("orders", orders=101))
    assert rules(outcome.findings) == ["message_field_missing"] * 2
    assert {p.status for p in outcome.passes if p.status != "skipped"} == {status}


@pytest.mark.parametrize("change", [101, 102, 104, 105, 106])
def test_agents_receive_evidence_without_names(sim, change):
    models, _ = gateway({"primary": claude(sim), "second": claude(sim)}, Recorder())
    noise = Fact(
        provider="builds",
        kind="build",
        title=str(CANARIES),
        reference="1",
        signal="build_failed",
        source="orders",
        observed_at=datetime.now(UTC),
    )
    compared = shop("orders", orders=change)
    outcome = Engine(models, ["primary"], "second").review(
        compared, [workload("orders", "OTHER"), noise]
    )
    text = outcome.evidence.model_dump_json()
    body = json.loads(text)
    known = {fact["id"] for fact in body["facts"]}
    assert len(body["findings"]) == len(outcome.findings) > 0
    for item in body["findings"]:
        assert set(item["facts"]) <= known
    for finding in outcome.findings:
        for item in finding.evidence:
            assert item.path not in text
            assert f'"{item.symbol}"' not in text
    assert not [value for value in CANARIES.values() if str(value) in text]


def test_a_change_without_behaviour_asks_nobody():
    script = Script(a="supported", v="stands")
    outcome = review(103, script, ["a"])
    assert script.asked == []
    assert outcome.findings == outcome.signals == outcome.evidence.facts == []
    assert {item.status for item in outcome.passes} == {"skipped"}

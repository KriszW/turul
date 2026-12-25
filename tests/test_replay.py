"""The labelled replay: the shipped cases hold, and the scoring itself is right."""

import json

import pytest

from lab.replay import Case, load_cases, main, replay, score, totals
from turul.review.engine import Engine

from .models import claude, gateway
from .test_engine import CANARIES


def test_the_rules_find_every_labelled_problem_and_invent_none():
    scores = replay(load_cases(), Engine(None, [], None))
    summary = totals(scores)
    assert summary["cases"] >= 25 and summary["clean_cases"] >= 8
    assert (summary["missed"], summary["false_alarms"]) == (0, 0), [
        item for item in scores if item.missed or item.alarms
    ]


def test_models_confirm_what_the_rules_only_suspect(sim):
    models, _ = gateway({"a": claude(sim), "b": claude(sim)})
    scores = replay(load_cases(), Engine(models, ["a"], "b"))
    summary = totals(scores)
    assert summary["only_signalled"] == summary["missed"] == 0
    # The scripted model names every changed function without a test, and most have none.
    # Whether a real model should is what a replay with one measures; nothing else may appear.
    assert {alarm for item in scores for alarm in item.alarms} <= {"change_untested"}
    assert summary["found"] == summary["expected"]
    sent = "".join(request.body.decode() for request in sim.requests)
    assert not [name for name, canary in CANARIES.items() if canary in sent]


def test_scoring_tells_missed_weak_and_invented_apart():
    case = next(case for case in load_cases() if case.change == {"orders": 102})
    outcome = Engine(None, [], None).review(case.comparison())
    found = outcome.findings
    assert score(case, found, []).found == case.expect
    assert score(case, [], found).weak == case.expect
    assert score(case, [], []).missed == case.expect
    clean = Case("clean", change={"orders": 103})
    assert score(clean, found, []).alarms == ["authorization_removed"]
    wrong = Case("wrong", change={"orders": 102}, expect=["authorization_removed orders:x.cs"])
    assert score(wrong, found, []).missed == wrong.expect


@pytest.mark.parametrize(
    "case",
    [
        {"name": "nothing"},
        {"name": "both", "change": {"orders": 101}, "edits": {"orders": {}}},
        {"name": "typo", "change": {"orders": 101}, "expect": ["mesage_field_missing a:b"]},
    ],
)
def test_labels_are_checked(case):
    with pytest.raises(ValueError, match=case["name"]):
        Case(**case)


def test_an_edit_must_apply():
    case = Case("stale", edits={"orders": {"src/Topics.cs": [["no such text", ""]]}})
    with pytest.raises(ValueError, match="stale"):
        case.comparison()


def test_the_command_reports_and_fails_on_a_miss(tmp_path, capsys):
    assert main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["missed"] == 0
    cases = tmp_path / "cases.yaml"
    cases.write_text("- {name: wrong, change: {orders: 103}, expect: [lock_removed]}", "utf-8")
    assert main(["--cases", str(cases)]) == 1
    assert "missed: lock_removed" in capsys.readouterr().out

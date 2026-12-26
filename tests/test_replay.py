"""The labelled replay: the shipped cases hold, and the scoring itself is right."""

import json

import pytest

from lab.replay import Case, load_cases, main, replay, score, totals
from turul.intelligence.rules import Candidate


def test_the_rules_find_every_labelled_problem_and_invent_none():
    scores = replay(load_cases())
    summary = totals(scores)
    assert summary["cases"] >= 25 and summary["clean_cases"] >= 8
    assert (summary["missed"], summary["false_alarms"]) == (0, 0), [
        item for item in scores if item.missed or item.alarms
    ]


def test_scoring_tells_missed_weak_and_invented_apart():
    case = next(case for case in load_cases() if case.change == {"orders": 102})
    found = case.comparison().candidates()
    suspected = [Candidate(item.rule, "indicated", item.atoms, item.params) for item in found]
    assert score(case, found).found == case.expect
    assert score(case, suspected).weak == case.expect
    assert score(case, []).missed == case.expect
    clean = Case("clean", change={"orders": 103})
    assert score(clean, found).alarms == ["authorization_removed"]
    assert not score(clean, suspected).alarms
    wrong = Case("wrong", change={"orders": 102}, expect=["authorization_removed orders:x.cs"])
    assert score(wrong, found).missed == wrong.expect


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

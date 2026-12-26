"""The labelled questions: what is needed is found, and the scoring itself is right."""

import json
import os
from pathlib import Path

import pytest
import yaml

from lab import tasks
from lab.labels import TASKS
from lab.questions import (
    Need,
    Question,
    in_the_shop,
    load_questions,
    main,
    measure,
    score,
    totals,
)
from tests.conftest import needs_databases
from turul.contracts import Found, Item, Lookup

POSTGRES = os.environ.get("TURUL_TEST_POSTGRES", "")


def item(text, place="docs/a.md", source="orders"):
    return Item(
        kind="file", source=source, title="A", place=place, text=text, open=Lookup(tool="open")
    )


def test_the_lab_only_suggests_questions_that_it_can_answer():
    known = {question.ask for question in load_questions() if question.needs}
    folder = Path(__file__).parent.parent / "lab" / "context" / "profiles"
    for path in folder.glob("*.yaml"):
        profile = yaml.safe_load(path.read_text("utf-8"))
        assert set(profile.get("examples", [])) <= known, path.name


@pytest.mark.integration
@pytest.mark.skipif(*needs_databases[1].args, **needs_databases[1].kwargs)
def test_what_an_answer_needs_is_found_and_nothing_else_leaks():
    questions = load_questions()
    summary = totals(in_the_shop(POSTGRES, questions))
    assert summary["questions"] >= 25 and summary["unanswerable"] >= 5
    assert (summary["missed"], summary["leaked"]) == (0, 0)
    # What the first evidence has saves a model a step. Raise this when it gets better.
    assert summary["found_first"] >= 36
    assert summary["characters_at_first"] < 10_000


@pytest.mark.integration
@pytest.mark.skipif(*needs_databases[1].args, **needs_databases[1].kwargs)
def test_the_command_reports_and_fails_on_a_miss(tmp_path, capsys):
    labels = tmp_path / "questions.yaml"
    labels.write_text(
        "- ask: Who may cancel an order?\n"
        "  needs:\n"
        "    - {in: orders docs/ordering.md, says: a rule that nobody wrote, so: Everybody.}\n"
        "  never: [authenticated member of staff]\n",
        "utf-8",
    )
    common = ["--postgres", POSTGRES, "--questions", str(labels)]
    assert main(common) == 1
    printed = capsys.readouterr().out
    assert "missed: Everybody." in printed and "leaked: authenticated member" in printed
    assert main([*common, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["totals"]["missed"] == 1


@pytest.mark.integration
@pytest.mark.skipif(*needs_databases[1].args, **needs_databases[1].kwargs)
def test_the_context_of_a_task_has_what_it_needs():
    labelled = load_questions(TASKS)
    scores = tasks.in_the_shop(POSTGRES, labelled)
    summary = tasks.totals(scores)
    assert summary["tasks"] >= 13 and summary["needed"] >= 33
    assert (summary["missed"], summary["leaked"]) == (0, 0), scores
    # What is written around the evidence is not counted, so there is a little on top.
    assert all(item.size < task.most * 1.5 for item, task in zip(scores, labelled, strict=True))
    # There is nothing about it, and that is what the agent is told.
    assert scores[-1].found == 0


@pytest.mark.integration
@pytest.mark.skipif(*needs_databases[1].args, **needs_databases[1].kwargs)
def test_the_command_for_tasks_reports_and_fails_on_a_miss(tmp_path, capsys):
    labels = tmp_path / "tasks.yaml"
    labels.write_text(
        "- ask: SHOP-12\n"
        "  needs:\n"
        "    - {in: tickets SHOP-12, says: a rule that nobody wrote, so: Everybody.}\n"
        "  never: [The link has to go]\n",
        "utf-8",
    )
    common = ["--postgres", POSTGRES, "--tasks", str(labels)]
    assert tasks.main(common) == 1
    printed = capsys.readouterr().out
    assert "missed: Everybody." in printed and "leaked: The link has to go" in printed
    assert tasks.main([*common, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["totals"]["missed"] == 1


@pytest.mark.parametrize("main", [main, tasks.main])
def test_the_commands_need_a_database(monkeypatch, capsys, main):
    monkeypatch.delenv("TURUL_TEST_POSTGRES", raising=False)
    with pytest.raises(SystemExit):
        main([])
    assert "--postgres is needed" in capsys.readouterr().err


def test_scoring_tells_early_late_missed_and_leaked_apart():
    needs = [
        Need(["orders docs/a.md"], "one line of text", "early"),
        Need(["shipping docs/a.md", "orders docs/b.md"], "two", "late"),
        Need(["orders docs/a.md"], "two", "elsewhere"),
    ]
    question = Question("What?", needs=needs, never=["secret", "nothing"])
    first = [Found(items=[item("one line\nof text")], gaps=["down"])]
    later = [Found(items=[item("two, and a secret", "docs/b.md")], gaps=["down"])]
    found = score(question, first, later)
    assert (found.first, found.later, found.missed) == (["early"], ["late"], ["elsewhere"])
    assert found.leaked == ["secret"] and found.gaps == ["down"]
    summary = totals([found, score(Question("Nothing?"), [], [])])
    assert summary["complete_at_first"] == 0 and summary["unanswerable"] == 1


def test_a_follow_up_starts_with_what_the_earlier_answer_rests_on():
    class Desk:
        def run(self, lookups):
            return [
                Found(items=[facts[key]] if (key := one.reference) in facts else [])
                for one in lookups
            ]

    facts = {
        name: item(name, name).model_copy(update={"open": Lookup(tool="open", reference=name)})
        for name in ("a.md", "b.md")
    }
    need = Need(["orders a.md"], "a.md", "known")
    early = Question(
        "Why?", needs=[need], lookups=[Lookup(tool="open", reference=n) for n in facts]
    )
    questions = [
        early,
        Question("And then?", follows="Why?", needs=[need]),
        Question("Then?", needs=[need]),
    ]
    found = measure(questions, lambda who, profile: Desk())
    assert [(one.first, one.later, one.missed) for one in found] == [
        ([], ["known"], []),
        (["known"], [], []),
        ([], [], ["known"]),
    ]


@pytest.mark.parametrize(
    "label",
    [
        "- {ask: What, need: []}",
        "- {ask: What, needs: [{in: orders a.md, says: x}]}",
        "- {ask: What, lookups: [{tool: delete}]}",
        "- {ask: What, follows: Why}",
        "[{ask: Why}, {ask: What, who: bob, follows: Why}]",
    ],
)
def test_labels_are_checked(tmp_path, label):
    path = tmp_path / "questions.yaml"
    path.write_text(label, "utf-8")
    with pytest.raises((TypeError, KeyError, ValueError)):
        load_questions(path)

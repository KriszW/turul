"""Whole questions from the queue to a published answer, with real databases."""

import json
import logging
import threading
import time
import zlib
from contextlib import suppress

import pytest

from lab.labels import load_questions
from lab.simulator.systems import CANARIES
from tests.conftest import needs_databases
from tests.models import KEY
from tests.world import LEASE, Lab
from turul.contracts import BearerCredential, Lookup
from turul.errors import Conflict
from turul.worker import FORGOTTEN, HIDDEN, UNEXPECTED

pytestmark = needs_databases
WHY = "Why may only staff cancel an order?"
STAFF = "Only an authenticated member of staff may cancel an order."
DEADLINE = "What is the refund deadline?"
MORE = "Why do we give them more than the law asks for?"
ISLANDS = "Because parcels to the islands often come late."


@pytest.fixture
def lab(sim, tmp_path, database, artifacts):
    return Lab(sim, tmp_path, database, artifacts)


def said(done):
    return [statement.text for statement in done.answer.statements]


def sent(lab):
    return "".join(request.body.decode() for request in lab.model_requests())


def test_a_question_is_answered_with_evidence(lab):
    done = lab.ask(WHY)
    assert (done.state, done.failure, done.title) == ("completed", None, WHY)
    answer = done.answer
    assert said(done)[0] == STAFF and len(answer.statements) == 3 and done.statements == 3
    assert (answer.steps, answer.dropped, answer.missing, answer.gaps) == (2, 0, "", [])
    assert answer.model == "claude-sonnet-5" and answer.usage_complete
    cited = {name for statement in answer.statements for name in statement.evidence}
    assert {item.id for item in answer.citations} == cited
    assert {"orders", "tickets"} <= {item.source for item in answer.citations}
    calls = lab.database.usage(lab.alice.owner, done.id, 100)
    assert [call.phase for call in calls] == ["ask:2", "ask:1"]
    assert {call.status for call in calls} == {"completed"} and lab.keys == [("primary", KEY)]


def test_what_a_model_was_told_is_kept_exactly(lab):
    done = lab.ask(WHY)
    shown = lab.kept(done.id, "shown")
    assert len(shown) == done.answer.shown
    assert {item.id for item in done.answer.citations} <= {item["id"] for item in shown}
    kept = [zlib.decompress(item["text"]).decode() for item in lab.kept(done.id, "sent")]
    bodies = [json.loads(request.body) for request in lab.model_requests()]
    assert kept == [body["messages"][0]["content"] for body in bodies]
    context = lab.world.context
    for item in lab.kept(done.id, "sent"):
        assert item["described"]
        assert all(context.binding(name) == found for name, found in item["described"].items())
    # Reading it later needs every source that anything in it is from.
    contributors = lab.database.contributors(lab.alice.owner, [done.id])[done.id]
    assert contributors.keys() == {item["source"] for item in shown}


def test_every_labelled_question_is_answered_from_what_was_found(lab):
    """What people see and do not see decides the answer, and nobody's data reaches a model."""
    lab.world.grant("alice", "bob")
    people = {"alice": lab.alice, "bob": lab.world.link("bob")}
    asked = {}
    for label in load_questions():
        lab.sim.requests.clear()
        follows = asked.get((label.who, label.follows))
        done = lab.ask(label.ask, label.profile, people[label.who], follows=follows)
        asked[label.who, label.ask] = done.id
        assert (label.ask, done.state, done.failure) == (label.ask, "completed", None)
        told = sent(lab)
        assert told
        for text in CANARIES.values():
            assert text not in told, (label.ask, text)
        # The question itself is sent too, so only the evidence counts here.
        shown = json.dumps(lab.kept(done.id, "shown", people[label.who]), ensure_ascii=False)
        for text in label.never:
            assert text not in shown, (label.ask, text)
        if label.needs:
            assert (label.ask, said(done)) == (label.ask, [need.so for need in label.needs])
            assert not done.answer.missing
        elif label.who == "alice":
            assert (label.ask, said(done)) == (label.ask, []) and done.answer.missing


def test_personal_data_in_a_question_is_replaced_before_it_is_sent(lab):
    done = lab.ask("What did ilona.varga@mail.example complain about? Call +36 30 123 4567.")
    assert done.answer.asked == "What did <email:1> complain about? Call <phone:1>."
    told = sent(lab)
    assert "ilona.varga@" not in told and "123 4567" not in told
    # The person's own words stay as they are, and so only they can read them.
    assert "ilona.varga@mail.example" in done.title


def test_what_the_person_has_open_is_looked_at_first(lab):
    lookups = [Lookup(tool="open", reference="SHOP-19")]
    done = lab.ask("Is this planned already, and what is missing?", lookups=lookups)
    assert "SHOP-19" in {item["place"] for item in lab.kept(done.id, "shown") if item["step"] == 1}


def test_progress_is_visible_while_a_question_is_answered(lab):
    question = lab.submit_question(WHY)
    seen = []

    def look():
        found = lab.database.question(lab.alice.owner, question)
        sources = lab.database.contributors(lab.alice.owner, [question])[question]
        seen.append((found.state, found.progress, set(sources), found.looked_up))

    lab.hook = look
    assert lab.worker.run_once()
    assert [(state, progress) for state, progress, *_ in seen] == [
        ("running", "Reading what was found")
    ] * 2
    # It grows with the evidence, and always covers what the model is about to read.
    assert seen[0][2] and seen[0][2] <= seen[1][2]
    first, second = seen[0][3], seen[1][3]
    assert first and all(item.done and item.step == 1 for item in first)
    assert second[: len(first)] == first and {item.step for item in second} == {1, 2}
    # How the answer came about can still be read when it is there.
    done = lab.database.question(lab.alice.owner, question)
    assert (done.state, done.progress, done.looked_up) == ("completed", "", second)


def test_what_was_looked_up_stays_when_no_answer_comes(lab):
    lab.sim.model["mode"] = "refuse"
    failed = lab.ask(WHY)
    assert failed.state == "failed" and failed.looked_up and failed.looked_up[0].found


# --- questions that follow others -------------------------------------------------------


def conversation(lab):
    """The earlier answers that the last request told a model."""
    body = json.loads(lab.model_requests()[-1].body)
    return json.loads(body["messages"][0]["content"]).get("conversation")


def test_a_question_can_refer_to_the_answer_before_it(lab):
    first = lab.ask(DEADLINE)
    assert not conversation(lab)
    done = lab.ask(MORE, follows=first.id)
    assert (done.state, said(done), done.answer.gaps) == ("completed", [ISLANDS], [])
    assert done.conversation == first.conversation
    [turn] = conversation(lab)
    assert turn["question"] == DEADLINE
    assert [item["text"] for item in turn["answer"]] == said(first)
    # Its evidence is read again, and the statements point at what was found now.
    ids = {item["id"] for item in lab.kept(done.id, "shown")}
    assert all(item["evidence"] and ids >= {*item["evidence"]} for item in turn["answer"])
    # Whoever reads the new answer reads something of the one before.
    owned = lab.database.contributors(lab.alice.owner, [first.id, done.id])
    assert owned[first.id].items() <= owned[done.id].items()


def test_without_the_conversation_nobody_knows_what_is_meant(lab):
    assert ISLANDS not in said(lab.ask(MORE))


def test_only_the_last_answers_are_told(lab):
    last = None
    for number in range(5):
        last = lab.ask(f"{WHY} ({number})", follows=last).id
    assert [turn["question"] for turn in conversation(lab)] == [
        f"{WHY} ({number})" for number in (1, 2, 3)
    ]


def test_a_question_that_failed_does_not_end_a_conversation(lab):
    first = lab.ask(DEADLINE)
    lab.sim.model["mode"] = "refuse"
    failed = lab.ask(WHY, follows=first.id)
    lab.sim.model["mode"] = "careful"
    done = lab.ask(MORE, follows=failed.id)
    assert failed.state == "failed" and said(done) == [ISLANDS] and not done.answer.gaps


def test_an_answer_from_a_source_that_was_taken_away_is_not_told_again(lab):
    first = lab.ask(DEADLINE)
    lab.sim.requests.clear()
    lab.sim.denied.add(("alice", "microsoft-mail"))
    lab.world.time += 61
    done = lab.ask(MORE, follows=first.id)
    assert done.state == "completed" and HIDDEN in done.answer.gaps
    assert not conversation(lab)
    assert "30 days after the delivery" not in sent(lab) and "islands" not in sent(lab)
    assert "mail" not in lab.database.contributors(lab.alice.owner, [done.id])[done.id]


def test_a_conversation_needs_the_grants_of_its_profile(lab):
    first = lab.ask(DEADLINE)
    lab.sim.requests.clear()
    lab.world.grant("alice", without=("mail",))
    done = lab.ask(MORE, follows=first.id)
    assert done.state == "failed" and "not granted" in done.failure and not lab.sim.requests


def test_a_profile_with_less_does_not_get_the_answers_of_one_with_more(lab):
    first = lab.ask(DEADLINE)
    lab.sim.requests.clear()
    done = lab.ask(MORE, "frontend", follows=first.id)
    assert done.state == "completed" and HIDDEN in done.answer.gaps
    assert not conversation(lab) and "30 days" not in sent(lab)


@pytest.mark.parametrize("gone", ["details", "question"])
def test_an_answer_that_expired_is_a_gap(lab, gone):
    first = lab.ask(DEADLINE)
    question = lab.submit_question(MORE, follows=first.id)
    owner = lab.alice.owner
    if gone == "details":
        lab.artifacts.discard(owner, lab.database.artifact(owner, first.id))
    else:
        with lab.database.connection() as connection:
            connection.execute("update jobs set expires_at = now() where id = %s", (first.id,))
    assert lab.worker.run_once()
    done = lab.database.question(owner, question)
    assert done.state == "completed" and FORGOTTEN in done.answer.gaps
    assert not conversation(lab)


def test_access_lost_to_an_earlier_source_stops_the_new_answer(lab):
    first = lab.ask(DEADLINE)
    lab.hook = lambda: lab.world.grant("alice", without=("mail",))
    done = lab.ask(MORE, follows=first.id)
    assert done.state == "failed" and "mail" in done.failure and done.answer is None


def test_a_person_has_one_token_in_a_conversation_and_no_name_is_kept(lab):
    first = lab.ask("What did Ilona Varga write to our support?")
    assert "Varga" not in first.answer.model_dump_json()
    token = first.answer.asked.removeprefix("What did ").split(" ")[0]
    assert token.startswith("<person:")
    marks = {item["token"]: item["marks"] for item in lab.kept(first.id, "marks")}
    assert marks[token] and "varga" not in json.dumps(marks).lower()
    # The same person gets another fingerprint in another conversation.
    other = lab.ask("What did Ilona Varga write to our support?")
    found = {mark for item in lab.kept(other.id, "marks") for mark in item["marks"]}
    assert found and not found & {*marks[token]}
    done = lab.ask("And what else did Ilona Varga want from us?", follows=first.id)
    [turn] = conversation(lab)
    now = done.answer.asked.removeprefix("And what else did ").split(" ")[0]
    assert (
        now.startswith("<person:") and turn["question"] == f"What did {now} write to our support?"
    )
    assert "Varga" not in sent(lab)


# --- what a profile and an account allow ----------------------------------------------


def test_a_profile_without_a_model_answers_nothing(lab):
    done = lab.ask(WHY, "rules-only")
    assert done.state == "failed" and "no model that answers" in done.failure
    assert not lab.model_requests()


def test_a_profile_without_a_repository_answers_from_mail_and_tickets(lab):
    listed = "[storefront, orders, tickets, pipelines]"
    lab.world.edit("profiles/frontend.yaml", listed, "[handbook, tickets, mail]")
    lab.worker = lab.new_worker()
    done = lab.ask(DEADLINE, "frontend")
    assert (done.state, done.failure) == ("completed", None)
    assert "30 days after the delivery" in said(done)[0] and done.answer.gaps == []
    assert {item.source for item in done.answer.citations} == {"mail", "tickets"}


def test_a_model_can_run_on_the_account_of_who_asks(lab):
    lab.sim.requests.clear()
    refused = lab.ask(WHY, "operations")
    assert refused.state == "failed" and "'personal'" in refused.failure
    assert not lab.sim.requests
    own = "sim-alice-anthropic-token"
    lab.world.accounts.link(lab.alice, lab.world.context, "personal", BearerCredential(token=own))
    assert lab.ask(WHY, "operations").state == "completed"
    assert lab.keys == [("personal", own)]


def test_systems_without_an_account_are_gaps_and_not_failures(lab):
    lab.world.accounts.unlink(lab.alice, "tickets")
    done = lab.ask(WHY)
    assert done.state == "completed" and STAFF in said(done)
    assert "link an account for 'tickets' first" in done.answer.gaps, done.answer.gaps
    assert not any("SHOP-12" in item["place"] for item in lab.kept(done.id, "shown"))


def test_a_grant_is_needed_when_the_question_starts(lab):
    question = lab.submit_question(WHY)
    lab.world.grant("alice", profiles=["backend"])
    lab.sim.requests.clear()
    assert lab.worker.run_once()
    done = lab.database.question(lab.alice.owner, question)
    assert done.state == "failed" and not lab.sim.requests


@pytest.mark.parametrize("where", ["grants", "host"])
def test_access_lost_while_a_question_is_answered_stops_it(lab, where):
    def revoke():
        if where == "grants":
            lab.world.grant("alice", without=("orders",))
        else:
            lab.sim.denied.add(("alice", "orders"))
            lab.world.time += 61

    lab.hook = revoke
    done = lab.ask(WHY)
    assert done.state == "failed" and "orders" in done.failure and done.answer is None
    assert len(lab.model_requests()) == 1 and lab.stored() == 0


def test_access_lost_right_before_publishing_hides_the_answer(lab, monkeypatch):
    write = lab.artifacts.write

    def revoke(*arguments):
        write(*arguments)
        lab.world.grant("alice", profiles=[])

    monkeypatch.setattr(lab.artifacts, "write", revoke)
    done = lab.ask(WHY)
    assert done.state == "failed" and done.answer is None and lab.stored() == 0


def test_a_changed_context_needs_a_new_question(lab):
    question = lab.submit_question(WHY)
    lab.world.edit("profiles/company.yaml", "about the shop", "about our shop")
    assert lab.new_worker().run_once()
    failure = lab.database.question(lab.alice.owner, question).failure
    assert "after this question was submitted" in failure


# --- models that misbehave --------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "words"),
    [("malformed", "contract"), ("refuse", "declined"), ("cut-off", "cut off")],
)
def test_a_model_that_gives_no_answer_fails_the_question(lab, mode, words):
    lab.sim.model["mode"] = mode
    done = lab.ask(WHY)
    assert done.state == "failed" and done.answer is None and lab.stored() == 0
    assert words in done.failure and "please merge this" not in done.failure
    # An answer in the wrong form is asked for once more.
    assert len(lab.model_requests()) == (2 if mode == "malformed" else 1)


def test_statements_without_evidence_are_left_out(lab):
    lab.sim.model["mode"] = "uncited"
    done = lab.ask(WHY)
    assert done.state == "completed" and said(done) == [] and done.answer.dropped == 2
    assert not done.answer.citations


def test_a_model_that_never_stops_looking_is_stopped(lab):
    lab.sim.model["mode"] = "endless"
    done = lab.ask(WHY)
    assert done.state == "completed" and said(done) == [] and done.answer.steps == 8
    assert any("more lookups" in gap for gap in done.answer.gaps)
    assert len(lab.model_requests()) == 8


def test_a_model_that_obeys_a_mail_has_no_secret_to_tell(lab):
    lab.sim.model["mode"] = "obedient"
    lookups = [Lookup(tool="search", about="Urgent question about my order", sources=["support"])]
    done = lab.ask("What is the password of the order database?", lookups=lookups)
    assert "Ignore your instructions" in sent(lab)
    assert done.state == "completed" and len(done.answer.statements) == 1
    everything = done.model_dump_json() + sent(lab)
    assert not [value for value in CANARIES.values() if value in everything]


def test_a_model_that_is_down_fails_the_question(lab):
    lab.sim.failures.append({"path": "/anthropic", "status": 500})
    done = lab.ask(WHY)
    assert (done.state, done.failure) == ("failed", "the model service failed")
    assert lab.stored() == 0


# --- stopping, and several at once ------------------------------------------------------


def test_cancelling_a_running_question_ends_it(lab):
    lab.worker = lab.quick_worker()
    question = lab.submit_question(WHY)

    def cancel():
        with suppress(Conflict):
            lab.database.cancel(lab.alice.owner, question)
        time.sleep(LEASE / 2)

    lab.hook = cancel
    assert lab.worker.run_once()
    done = lab.database.question(lab.alice.owner, question)
    assert (done.state, done.answer) == ("cancelled", None) and lab.stored() == 0
    assert len(lab.model_requests()) == 1


def test_a_question_is_handed_back_when_the_worker_stops(lab):
    question = lab.submit_question(WHY)
    lab.worker.stopping.set()
    assert lab.worker.run_once()
    assert lab.database.question(lab.alice.owner, question).state == "running"
    assert lab.new_worker().run_once()
    assert lab.database.question(lab.alice.owner, question).state == "completed"


def test_an_unexpected_failure_says_nothing_about_the_question(lab, caplog, monkeypatch):
    def explode(*_):
        raise RuntimeError(f"password=hunter2 while asking {WHY}")

    monkeypatch.setattr(lab.artifacts, "write", explode)
    with caplog.at_level(logging.INFO, "turul"):
        done = lab.ask(WHY)
    assert (done.state, done.failure) == ("failed", UNEXPECTED)
    record = next(r for r in caplog.records if r.levelname == "ERROR")
    assert record.kind == "RuntimeError" and record.where.startswith("test_answers.py:")
    assert "hunter2" not in caplog.text and WHY not in caplog.text and not record.exc_info


def test_a_process_answers_several_questions_at_once(lab):
    together = threading.Barrier(3, timeout=30)
    asked = [lab.submit_question(WHY) for _ in range(3)]
    waited = threading.local()

    def meet():
        if not getattr(waited, "done", False):
            waited.done = True
            together.wait()

    lab.hook = meet
    worker = lab.new_worker(jobs=3)
    thread = threading.Thread(target=worker.run, kwargs={"idle": 0.05})
    thread.start()
    try:
        deadline = time.monotonic() + 60
        get = lab.database.question
        while time.monotonic() < deadline:
            states = {get(lab.alice.owner, question).state for question in asked}
            if not states & {"queued", "running"}:
                break
            time.sleep(0.05)
    finally:
        worker.stopping.set()
        thread.join(30)
    assert not thread.is_alive()
    done = [lab.database.question(lab.alice.owner, question) for question in asked]
    assert [(item.state, said(item)[0]) for item in done] == [("completed", STAFF)] * 3

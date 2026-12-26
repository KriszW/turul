"""Jobs that change hands, and the process that carries them out, with real databases."""

import threading
import time
from contextlib import contextmanager
from datetime import timedelta

import psycopg
import pytest

from tests.conftest import needs_databases
from tests.world import LEASE, Lab
from turul.contracts import QuestionRequest
from turul.errors import Conflict, Expired
from turul.storage import Artifacts, Files

pytestmark = needs_databases
WHY = "Why may only staff cancel an order?"


@pytest.fixture
def lab(sim, tmp_path, database, artifacts):
    return Lab(sim, tmp_path, database, artifacts)


def now(lab, question):
    return lab.database.question(lab.alice.owner, question)


@contextmanager
def running(worker):
    """The worker as its process runs it."""
    thread = threading.Thread(target=worker.run, kwargs={"idle": 0.05})
    thread.start()
    try:
        yield
    finally:
        worker.stopping.set()
        thread.join(30)
    assert not thread.is_alive()


def until(check, seconds=60):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.05)


def test_a_stored_identity_must_match_the_owner(lab):
    question = lab.database.submit(
        lab.alice.owner,
        lab.world.person("bob").model_dump(mode="json"),
        QuestionRequest(profile="company", question=WHY),
        lab.world.context.revision,
    )
    lab.sim.requests.clear()
    assert lab.worker.run_once()
    assert now(lab, question).state == "failed" and not lab.sim.requests


def test_a_question_is_not_repeated_after_a_model_was_asked(lab):
    question = lab.submit_question(WHY)
    lab.hook = lab.worker.stopping.set
    assert lab.worker.run_once()
    asked = len(lab.model_requests())
    assert not lab.new_worker().run_once()
    done = now(lab, question)
    assert done.state == "interrupted" and "Submit again" in done.failure
    assert asked == 1 and len(lab.model_requests()) == asked


def test_a_worker_that_lost_its_job_cannot_publish_or_erase(lab, monkeypatch, postgres):
    """The first worker stalls while writing, and a second one finishes the question."""
    question = lab.submit_question(WHY)
    write, winner = lab.artifacts.write, lab.new_worker()

    def stall(*arguments):
        write(*arguments)
        monkeypatch.setattr(lab.artifacts, "write", write)
        with psycopg.connect(postgres) as connection:
            # As if no model had been asked yet. Otherwise nobody would start it again.
            connection.execute(
                "update jobs set inference_started = false,"
                " claimed_until = now() - interval '1 minute'"
            )
        assert winner.run_once()

    monkeypatch.setattr(lab.artifacts, "write", stall)
    assert lab.worker.run_once()
    done = now(lab, question)
    assert done.state == "completed"
    assert len(lab.kept(question, "shown")) == done.answer.shown
    assert lab.artifacts._db.manifests.count_documents({}) == 1


def test_an_outage_during_a_lease_stops_the_work(lab, monkeypatch):
    lab.worker = lab.quick_worker()
    question = lab.submit_question(WHY)

    def fail(*_):
        raise psycopg.OperationalError("host=secret-host password=secret")

    def cut():
        monkeypatch.setattr(lab.database, "renew", fail)
        time.sleep(LEASE + 0.2)

    lab.hook = cut
    assert lab.worker.run_once()
    monkeypatch.undo()
    assert now(lab, question).answer is None and len(lab.model_requests()) == 1
    lab.new_worker().run_once()
    assert now(lab, question).state == "interrupted"


def test_unreachable_storage_fails_the_question_without_a_partial_result(lab, monkeypatch):
    nowhere = Artifacts("mongodb://127.0.0.1:9/?serverSelectionTimeoutMS=100")
    monkeypatch.setattr(lab.worker, "_store", nowhere)
    done = lab.ask(WHY)
    assert done.state == "failed" and done.answer is None
    assert done.failure == "the details of this result could not be stored"
    with pytest.raises((Conflict, Expired)):
        lab.database.artifact(lab.alice.owner, done.id)


def test_the_process_removes_files_nobody_lists_any_more(lab, postgres):
    files = Files(lab.database)
    old, used = (files.add("binding", path, "digest", "text") for path in ("old.md", "used.md"))
    with psycopg.connect(postgres) as connection:
        connection.execute("update files set used_on = current_date - 31 where id = %s", (old,))
    with running(lab.worker):
        until(lambda: [*files.bodies([old, used])] == [used])


def test_the_process_works_through_outages_and_stops_when_told(lab, monkeypatch):
    claim, calls = lab.database.claim, []

    def flaky(lease):
        calls.append(lease)
        if len(calls) == 1:
            raise psycopg.OperationalError("down")
        return claim(lease)

    monkeypatch.setattr(lab.database, "claim", flaky)
    question = lab.submit_question(WHY)
    with running(lab.worker):
        until(lambda: now(lab, question).state == "completed")
        alive = lab.database.workers_alive
        assert alive(timedelta(minutes=1), lab.world.context.revision)
        assert not alive(timedelta(minutes=1), "another context")

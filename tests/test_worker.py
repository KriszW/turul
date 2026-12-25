"""Whole reviews from the queue to a published result, with real databases."""

import json
import logging
import threading
import time
from contextlib import suppress
from datetime import timedelta

import psycopg
import pytest

from lab.simulator.systems import CANARIES
from tests.conftest import needs_databases
from tests.models import KEY, claude
from tests.world import World
from turul.contracts import BearerCredential, ReviewRequest
from turul.errors import Conflict, Expired
from turul.worker import UNEXPECTED, Worker

pytestmark = needs_databases


class Lab:
    """One worker and everything around it. ``hook`` runs before each model request."""

    def __init__(self, sim, folder, database, artifacts):
        self.world = World(sim, folder, database)
        self.sim, self.database, self.artifacts = sim, database, artifacts
        self.alice = self.world.link("alice")
        self.hook = lambda: None
        self.keys = []
        self.worker = self.new_worker()

    def new_worker(self, **options):
        world = self.world
        return Worker(
            world.context,
            self.database,
            self.artifacts,
            world.gate,
            world.accounts,
            self._open,
            **options,
        )

    def _open(self, name, model, credential):
        key = credential.token.get_secret_value() if credential else KEY
        self.keys.append((name, key))
        adapter = claude(self.sim, key)
        ask = adapter.complete

        def complete(*arguments):
            self.hook()
            return ask(*arguments)

        adapter.complete = complete
        return adapter

    def submit(self, profile="backend", change=101, person=None, **values):
        person = person or self.alice
        body = {"profile": profile, "selection": {"change": change}, **values}
        return self.database.submit(
            person.owner,
            person.model_dump(mode="json"),
            ReviewRequest.model_validate(body),
            "",
            self.world.context.revision,
        )

    def review(self, *arguments, **values):
        review = self.submit(*arguments, **values)
        assert self.worker.run_once()
        return self.get(review)

    def get(self, review):
        return self.database.get(self.alice.owner, review)

    def model_requests(self):
        return [r for r in self.sim.requests if r.path.startswith("/anthropic")]

    def stored(self):
        """How many artifacts of any kind exist, published or not."""
        return sum(
            self.artifacts._db[name].count_documents({})
            for name in ("manifests", "nodes", "edges", "changes", "evidence")
        )


@pytest.fixture
def lab(sim, tmp_path, database, artifacts):
    return Lab(sim, tmp_path, database, artifacts)


def test_a_review_is_carried_out_and_published(lab):
    done = lab.review(tickets=["SHOP-12"])
    assert (done.state, done.failure) == ("completed", None)
    assert done.title == "Rename the customer field on OrderPlaced"
    assert [f.rule for f in done.result.findings] == ["message_field_missing"] * 2
    assert {item.source for f in done.result.findings for item in f.evidence} >= {
        "orders",
        "shipping",
        "notifications",
    }
    assert len(done.pins) == 6
    coverage = done.result.coverage
    assert {item.status for item in coverage.passes} <= {"completed", "skipped"}
    assert len(coverage.sources) == 12 and not coverage.context_gaps
    assert any("default branch" in text for text in coverage.limitations)
    stats = done.result.stats
    assert stats.files and stats.entities_changed and stats.links_checked
    assert done.result.usage_complete
    calls = lab.database.usage(lab.alice.owner, done.id, 100)
    assert len(calls) == len(lab.model_requests()) and {c.status for c in calls} == {"completed"}


def test_the_impact_graph_uses_real_names_and_no_aliases(lab):
    done = lab.review()
    artifact = lab.database.artifact(lab.alice.owner, done.id)
    nodes, _ = lab.artifacts.read(lab.alice.owner, artifact, "nodes")
    edges, _ = lab.artifacts.read(lab.alice.owner, artifact, "edges")
    known = {node["id"]: node for node in nodes}
    assert len(known) == len(nodes)
    assert all(edge["origin"] in known and edge["target"] in known for edge in edges)
    named = [
        (e["kind"], known[e["origin"]]["name"], known[e["target"]]["name"], known[e["target"]])
        for e in edges
    ]
    topic = next(node["name"] for node in nodes if node["kind"] == "topic")
    assert any(kind == "publish" and target == topic for kind, _, target, _ in named)
    assert {
        target["source"]
        for kind, origin, _, target in named
        if kind == "subscribe" and origin == topic
    } >= {"shipping", "notifications"}
    assert any(kind == "became" and "BuyerId" in target for kind, _, target, _ in named)
    # A model alias next to a real name would undo what models are not told.
    evidence, _ = lab.artifacts.read(lab.alice.owner, artifact, "evidence")
    aliases = {fact["id"] for fact in evidence[0]["facts"]}
    assert aliases and not aliases & set(known)


def test_what_is_stored_holds_no_source_and_models_see_no_names(lab):
    done = lab.review(tickets=["SHOP-12"])
    artifact = lab.database.artifact(lab.alice.owner, done.id)
    kinds = ("nodes", "edges", "changes", "evidence")
    stored = json.dumps([lab.artifacts.read(lab.alice.owner, artifact, k)[0] for k in kinds])
    stored += done.model_dump_json()
    sent = "".join(request.body.decode() for request in lab.model_requests())
    assert sent
    for canary in CANARIES.values():
        assert canary not in stored and canary not in sent
    for private in ("BuyerId", "OrderPlaced", "shipping", "SHOP-12", ".cs"):
        assert private not in sent


def test_files_behind_a_finding_are_listed_even_if_they_did_not_change(lab):
    done = lab.review()
    artifact = lab.database.artifact(lab.alice.owner, done.id)
    rows, _ = lab.artifacts.read(lab.alice.owner, artifact, "changes")
    status = {(row["source"], row["path"]): row["status"] for row in rows}
    cited = {(e.source, e.path) for finding in done.result.findings for e in finding.evidence}
    assert cited <= status.keys() and len(status) == len(rows)
    others = [row for row in rows if row["source"] != "orders"]
    assert {row["status"] for row in others} == {"unchanged"}
    assert all(row["base"] and row["head"] for row in others)
    assert done.result.stats.files == sum(row["status"] != "unchanged" for row in rows) == 1


def test_the_rules_work_without_a_model(lab):
    done = lab.review("rules-only", 102)
    assert [f.rule for f in done.result.findings] == ["authorization_removed"]
    assert not lab.model_requests() and not lab.keys
    assert done.result.coverage.limitations[0].startswith("Only the built-in rules ran")


def test_models_can_run_on_the_requesters_own_account(lab):
    lab.world.sim.requests.clear()
    refused = lab.review("operations")
    assert refused.state == "failed" and "'personal'" in refused.failure
    assert not lab.sim.requests
    own = "sim-alice-anthropic-token"
    lab.world.accounts.link(lab.alice, lab.world.context, "personal", BearerCredential(token=own))
    assert lab.review("operations").state == "completed"
    assert ("personal", own) in lab.keys and ("primary", KEY) in lab.keys


def test_an_unavailable_model_is_reported_and_the_rules_still_count(lab):
    lab.sim.failures.append({"path": "/anthropic", "status": 500})
    done = lab.review()
    assert done.state == "completed"
    assert [f.rule for f in done.result.findings] == ["message_field_missing"] * 2
    assert "failed" in {item.status for item in done.result.coverage.passes}
    assert not done.result.usage_complete


# --- access -----------------------------------------------------------------------


def test_a_grant_is_needed_when_the_review_starts(lab):
    lab.world.grant("alice", without=("metrics",))
    lab.sim.requests.clear()
    done = lab.review()
    assert done.state == "failed" and "not granted" in done.failure
    assert not lab.sim.requests


@pytest.mark.parametrize("where", ["grants", "host"])
def test_access_lost_during_a_review_stops_it(lab, where):
    def revoke():
        if where == "grants":
            lab.world.grant("alice", without=("shipping",))
        else:
            lab.sim.denied.add(("alice", "shipping"))
            lab.world.time += 61

    lab.hook = revoke
    done = lab.review()
    assert done.state == "failed" and "shipping" in done.failure and done.result is None
    # Requests that were already permitted may finish. No further phase starts.
    phases = {
        call.phase.split(":")[0] for call in lab.database.usage(lab.alice.owner, done.id, 100)
    }
    assert phases == {"review"} and lab.stored() == 0


def test_access_lost_right_before_publishing_hides_the_result(lab, monkeypatch):
    write = lab.artifacts.write

    def revoke(*arguments):
        write(*arguments)
        lab.world.grant("alice", profiles=[])

    monkeypatch.setattr(lab.artifacts, "write", revoke)
    done = lab.review("rules-only")
    assert done.state == "failed" and done.result is None and lab.stored() == 0


def test_a_changed_context_needs_a_new_submission(lab):
    review = lab.submit()
    lab.world.edit("profiles/backend.yaml", "Order service", "Orders service")
    assert lab.new_worker().run_once()
    assert "Submit it again" in lab.get(review).failure


def test_a_stored_identity_must_match_the_owner(lab):
    review = lab.database.submit(
        lab.alice.owner,
        lab.world.person("bob").model_dump(mode="json"),
        ReviewRequest.model_validate({"profile": "backend", "selection": {"change": 101}}),
        "",
        lab.world.context.revision,
    )
    lab.worker.run_once()
    assert lab.get(review).state == "failed" and not lab.model_requests()


# --- stopping, losing and recovering jobs -------------------------------------------


def quick(lab):
    """A worker that looks at its lease several times a second."""
    return lab.new_worker(lease=timedelta(seconds=0.4))


def test_cancelling_a_running_review_ends_it(lab):
    lab.worker = quick(lab)
    review = lab.submit()

    def cancel():
        with suppress(Conflict):
            lab.database.cancel(lab.alice.owner, review)
        time.sleep(0.4)

    lab.hook = cancel
    lab.worker.run_once()
    done = lab.get(review)
    assert (done.state, done.result) == ("cancelled", None) and lab.stored() == 0
    assert len(lab.model_requests()) <= 4


def test_a_review_is_handed_back_when_the_worker_stops(lab):
    review = lab.submit()
    lab.worker.stopping.set()
    lab.worker.run_once()
    assert lab.get(review).state == "running"
    assert lab.new_worker().run_once()
    assert lab.get(review).state == "completed"


def test_a_review_is_not_repeated_after_a_model_was_asked(lab):
    review = lab.submit()
    lab.hook = lab.worker.stopping.set
    lab.worker.run_once()
    asked = len(lab.model_requests())
    assert not lab.new_worker().run_once()
    done = lab.get(review)
    assert done.state == "interrupted" and "Submit again" in done.failure
    assert len(lab.model_requests()) == asked


def test_a_worker_that_lost_its_job_cannot_publish_or_erase(lab, monkeypatch, postgres):
    """The first worker stalls while writing, and a second one finishes the review."""
    review = lab.submit("rules-only")
    write, winner = lab.artifacts.write, lab.new_worker()

    def stall(*arguments):
        write(*arguments)
        monkeypatch.setattr(lab.artifacts, "write", write)
        with psycopg.connect(postgres) as connection:
            connection.execute("update reviews set claimed_until = now() - interval '1 minute'")
        assert winner.run_once()

    monkeypatch.setattr(lab.artifacts, "write", stall)
    lab.worker.run_once()
    assert lab.get(review).state == "completed"
    artifact = lab.database.artifact(lab.alice.owner, review)
    assert lab.artifacts.read(lab.alice.owner, artifact, "changes")[0]
    assert lab.artifacts._db.manifests.count_documents({}) == 1


def test_an_outage_during_a_lease_stops_the_work(lab, monkeypatch):
    lab.worker = quick(lab)
    review = lab.submit()

    def fail(*_):
        raise psycopg.OperationalError("host=secret-host password=secret")

    def cut():
        monkeypatch.setattr(lab.database, "renew", fail)
        time.sleep(0.5)

    lab.hook = cut
    lab.worker.run_once()
    monkeypatch.undo()
    assert lab.get(review).result is None
    lab.new_worker().run_once()
    assert lab.get(review).state == "interrupted"


# --- failures and logs --------------------------------------------------------------


def test_expected_failures_say_what_to_do(lab):
    assert "link an account for 'ledger' first" not in (lab.review("rules-only").failure or "")
    lab.world.accounts.unlink(lab.alice, "shipping")
    done = lab.review("rules-only")
    assert done.state == "failed" and "link an account for 'shipping' first" in done.failure


def test_unexpected_failures_are_logged_by_type_only(lab, caplog, monkeypatch):
    def explode(*_):
        raise RuntimeError("password=hunter2 in class Orders")

    monkeypatch.setattr(lab.artifacts, "write", explode)
    with caplog.at_level(logging.INFO, "turul"):
        done = lab.review("rules-only")
    assert (done.state, done.failure) == ("failed", UNEXPECTED)
    record = next(r for r in caplog.records if r.levelname == "ERROR")
    assert record.kind == "RuntimeError" and record.where.startswith("test_worker.py:")
    assert "hunter2" not in caplog.text and not record.exc_info


def test_unreachable_storage_fails_the_review_without_a_partial_result(lab, monkeypatch):
    from turul.storage import Artifacts

    monkeypatch.setattr(
        lab.worker, "_store", Artifacts("mongodb://127.0.0.1:9/?serverSelectionTimeoutMS=100")
    )
    done = lab.review("rules-only")
    assert (done.state, done.failure) == ("failed", "review artifacts could not be stored")
    with pytest.raises((Conflict, Expired)):
        lab.database.artifact(lab.alice.owner, done.id)


def test_the_process_works_through_outages_and_stops_when_told(lab, monkeypatch):
    claim, calls = lab.database.claim, []

    def flaky(lease):
        calls.append(lease)
        if len(calls) == 1:
            raise psycopg.OperationalError("down")
        return claim(lease)

    monkeypatch.setattr(lab.database, "claim", flaky)
    review = lab.submit("rules-only")
    thread = threading.Thread(target=lab.worker.run, kwargs={"idle": 0.05})
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while lab.get(review).state != "completed" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert lab.get(review).state == "completed"
        alive = lab.database.workers_alive
        assert alive(timedelta(minutes=1), lab.world.context.revision)
        assert not alive(timedelta(minutes=1), "another context")
    finally:
        lab.worker.stopping.set()
        thread.join(10)
    assert not thread.is_alive()

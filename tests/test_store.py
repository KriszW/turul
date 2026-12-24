import os
from uuid import uuid4

import pytest

from turul.store import GraphUnavailable, Store


@pytest.fixture
def store():
    if not os.getenv("TURUL_TEST_POSTGRES"):
        pytest.skip("requires disposable Postgres and Mongo databases")
    db = Store(os.environ["TURUL_TEST_POSTGRES"], os.environ["TURUL_TEST_MONGO"])
    db.initialize()
    yield db
    db.mongo.close()


def test_exclusive_claim_scope_and_usage(store):
    owner = uuid4().hex
    review = store.submit(owner, "dev", "base", "head", "rev", None)
    job = store.claim()
    assert job["id"] == review["id"]
    assert store.claim() is None
    assert store.get(owner + "x", job["id"]) is None
    for _ in range(2):
        store.record(job, "review", {"id": "test", "output_tokens": 42})
    assert len(store.usage(owner)) == 1
    assert not store.usage(owner + "x")
    graph = {"nodes": [{"id": "node"}], "edges": []}
    store.finish(job, graph, {"findings": []}, "digest")
    published = store.get(owner, job["id"])
    assert published["status"] == "completed"
    assert store.graph(published) == graph
    with pytest.raises(GraphUnavailable):
        store.graph(dict(published, owner=owner + "x"))


def test_expired_empty_graph_is_not_a_valid_empty_result(store):
    owner = uuid4().hex
    store.submit(owner, "dev", "base", "head", "rev", None)
    job = store.claim()
    empty = {"nodes": [], "edges": []}
    store.finish(job, empty, {"findings": []}, "digest")
    published = store.get(owner, job["id"])
    assert store.graph(published) == empty
    published["manifest"]["expires"] = 0
    with pytest.raises(GraphUnavailable):
        store.graph(published)


def test_crashed_worker_never_publishes_partial_results_or_repeats_charges(store):
    owner = uuid4().hex
    store.submit(owner, "dev", "base", "head", "rev", None)
    job = store.claim()
    store.record(job, "review", {"id": "call"})
    with store.sql() as conn:
        conn.execute(
            "UPDATE reviews SET deadline=now()-interval '1 minute' WHERE id=%s", (job["id"],)
        )
    assert store.claim() is None
    store.finish(job, {"nodes": [{"id": "stale"}], "edges": []}, {"findings": []}, "digest")
    record = store.get(owner, job["id"])
    assert record["status"] == "failed" and record["result"] is None
    assert len(store.usage(owner)) == 1
    other = store.submit(owner, "dev", "head", "next", "rev", None)
    current = store.claim()
    assert current["id"] == other["id"]
    store.fail(current, "simulated rejection")


def test_authenticated_api(store):
    from hashlib import sha256

    from fastapi.testclient import TestClient

    from turul.api import create_app
    from turul.config import Access, Context

    config = Context(
        version=1,
        providers={
            "app": {
                "kind": "github",
                "endpoint": "https://example.org",
                "options": {"owner": "shop", "repo": "app"},
            }
        },
        profiles={"default": {"primary": "app"}},
    )
    keys = [uuid4().hex, uuid4().hex]
    accounts = Access(
        accounts={
            f"user-{i}": {
                "profiles": ["default"],
                "providers": {"app": "scoped"},
                "key_hash": sha256(key.encode()).hexdigest(),
            }
            for i, key in enumerate(keys)
        }
    )
    with TestClient(create_app(store, lambda: (config, accounts))) as api:
        assert api.get("/health").status_code == 200
        assert api.get("/ready").status_code == 503
        worker = uuid4().hex
        store.heartbeat(worker, "previous")
        assert api.get("/ready").status_code == 503
        store.heartbeat(worker, config.revision)
        assert api.get("/ready").status_code == 200
        with store.sql() as db:
            db.execute(
                "UPDATE worker_presence SET seen=now()-interval '1 minute' WHERE worker=%s",
                (worker,),
            )
        assert api.get("/ready").status_code == 503
        assert api.get("/v1/me").status_code == 401
        api.headers["Authorization"] = f"Bearer {keys[0]}"
        assert api.get("/v1/me").json()["sub"] == "user-0"
        assert api.post("/v1/reviews", json={"profile": "other"}).status_code == 403
        rejected = api.post("/v1/reviews", json={"base": "--bad", "token": "canary"})
        assert rejected.status_code == 422 and "canary" not in rejected.text
        pending = api.post("/v1/reviews", json={}).json()
        path = "/v1/reviews/" + pending["id"]
        assert api.get(path).json()["status"] == "queued"
        assert api.get("/v1/diff/" + pending["id"]).status_code == 409
        job = store.claim()
        store.fail(job, "denied")
        api.headers["Authorization"] = f"Bearer {keys[1]}"
        assert api.get(path).status_code == 404
        assert api.get("/v1/diff/" + pending["id"]).status_code == 404
        api.headers["Authorization"] = f"Bearer {keys[0]}"
        accounts.accounts["user-0"].providers.clear()
        assert api.get(path).status_code == 403
        assert api.get("/v1/profiles").json() == []

import os
from uuid import uuid4

import pytest

from turul.store import Store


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
    store.finish(job, graph, {"findings": []})
    assert store.get(owner, job["id"])["status"] == "completed"
    assert store.graph(job) == graph
    assert not store.graph(dict(job, owner=owner + "x"))["nodes"]

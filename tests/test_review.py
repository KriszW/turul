import pytest

from turul.config import Profile
from turul.review import observer, review, score


@pytest.mark.parametrize("confirmed", [True, False])
async def test_verification_and_replay(confirmed):
    candidate = {
        "path": "app/lib.py",
        "line": 3,
        "rule": "changed_signature",
        "evidence": ["x", "y"],
    }
    graph = {
        "nodes": [{"id": k, "symbol_id": k} for k in ("x", "y")],
        "changes": [{"path": "app/lib.py", "line": 3, "kind": "signature", "impact": ["y"]}],
        "candidates": [candidate, candidate, {**candidate, "evidence": ["x", "unknown"]}],
    }
    profile = Profile(primary="app", reviewers=["a", "b"], verifier="c")
    calls = []

    async def invoke(model, items, phase):
        assert len(items) == 1
        calls.append((model, phase))
        return [0] if model == "b" or (phase == "verify" and confirmed) else []

    report = await review(graph, profile, invoke)
    assert calls == [("a", "review"), ("b", "review"), ("c", "verify")]
    assert "downstream" in report["checks"]
    assert len(report["findings"]) == int(confirmed)
    assert score([x["rule"] for x in report["findings"]], ["changed_signature"])["recall"] == int(
        confirmed
    )
    assert score([], [])["false_positives"] == 0


def test_usage_failure_is_passive(caplog):
    class Offline:
        def record(self, *args):
            raise ConnectionError("sensitive exception")

    observer(Offline(), {}, "verify")({})
    assert "sensitive" not in caplog.text

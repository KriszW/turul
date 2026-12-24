import subprocess

import pytest

from turul.config import Context, Grant
from turul.context import local_snapshot, observations, resolve


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=test@example.invalid", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "--quiet")
    for text in ("def greet(name): return name", "def greet(): return 'friend'"):
        (tmp_path / "lib.py").write_text(text)
        (tmp_path / "use.py").write_text("from lib import greet\ngreet('hello')")
        git("add", ".")
        git("commit", "-m", "revision")
    (tmp_path / "lib.py").write_text("uncommitted")
    return str(tmp_path)


async def test_immutable_snapshots(repo):
    config = Context(
        version=1,
        providers={"code": {"kind": "local-git", "endpoint": repo}},
        profiles={"dev": {"primary": "code"}},
    )
    grant = Grant(profiles=["dev"], providers={"code": ""})
    before, after, refs, _ = await resolve(
        config, grant, {"profile": "dev", "base": "HEAD~1", "head": "HEAD"}
    )
    assert refs["base"] != refs["head"]
    assert "name" in before["code/lib.py"]
    assert "friend" in after["code/lib.py"]
    with pytest.raises(ValueError):
        local_snapshot(repo, "--help")


def test_observations_exclude_unrelated_builds_and_personal_data():
    facts = {
        "shop": [
            {"kind": "build", "revisions": ["old"], "status": "failed"},
            {"kind": "build", "revisions": ["head"], "status": "succeeded"},
            {"workload": "a", "desired": 3, "ready": 1},
            {"kind": "ticket", "description": "customer@example.invalid"},
        ]
    }
    assert observations(facts, "head") == [
        {"source": "shop", "signal": "head_build", "status": "succeeded"},
        {"source": "shop", "signal": "workload", "status": "under_replicated"},
    ]

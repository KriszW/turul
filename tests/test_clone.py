"""The checkouts that the lab makes of its repositories."""

import subprocess

import pytest

from lab.clone import clone
from lab.environment import LabError
from lab.simulator.repositories import load_shop


def git(folder, *arguments):
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, check=True)
    return done.stdout.decode().strip()


@pytest.mark.parametrize("name", sorted(load_shop()))
def test_a_checkout_has_the_commits_of_the_simulated_host(name, tmp_path):
    repository = load_shop()[name]
    clone(name, tmp_path / name)
    main = repository.branches["main"]
    assert git(tmp_path / name, "rev-parse", "HEAD") == main
    assert git(tmp_path / name, "status", "--porcelain") == ""
    assert git(tmp_path / name, "rev-list", "main").split() == [
        commit.revision for commit in repository.history(main)
    ]
    for branch, revision in repository.branches.items():
        assert git(tmp_path / name, "rev-parse", f"origin/{branch}") == revision
        listed = git(tmp_path / name, "ls-tree", "-r", "--name-only", revision).split("\n")
        assert set(listed) == set(repository.commits[revision])
    assert "refs/lab" not in git(tmp_path / name, "for-each-ref")


def test_a_checkout_needs_a_known_repository_and_an_empty_folder(tmp_path):
    with pytest.raises(LabError, match=r"no repository nothing, only .*orders"):
        clone("nothing", tmp_path / "new")
    assert not (tmp_path / "new").exists()
    (tmp_path / "mine.txt").write_text("keep me", "utf-8")
    with pytest.raises(LabError, match="exists already"):
        clone("orders", tmp_path)
    with pytest.raises(LabError, match="exists already"):
        clone("orders", tmp_path / "mine.txt")
    assert (tmp_path / "mine.txt").read_text("utf-8") == "keep me"

"""Synthetic repositories with real Git identities, a history and numbered changes."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .company import Human, load_company

SHOP = Path(__file__).parent.parent / "shop"
# In every commit, because the story moves with today and the identities must not.
SIGNATURE = "Shop <shop@turul.example> 1767225600 +0000"


def _identity(kind: str, data: bytes) -> str:
    header = f"{kind} {len(data)}\0".encode()
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def blob_id(data: bytes) -> str:
    return _identity("blob", data)


def tree_id(files: dict[str, bytes]) -> str:
    rows = []
    folders: dict[str, dict[str, bytes]] = {}
    for path, data in files.items():
        name, _, rest = path.partition("/")
        if rest:
            folders.setdefault(name, {})[rest] = data
        else:
            rows.append((name, "100644", blob_id(data)))
    rows += [(f"{name}/", "40000", tree_id(inside)) for name, inside in folders.items()]
    return _identity(
        "tree",
        b"".join(
            f"{mode} {name.rstrip('/')}\0".encode() + bytes.fromhex(identity)
            for name, mode, identity in sorted(rows, key=lambda row: row[0].encode())
        ),
    )


def commit_id(files: dict[str, bytes], message: str, parent: str | None) -> str:
    lines = [f"tree {tree_id(files)}", *([f"parent {parent}"] if parent else [])]
    lines += [f"author {SIGNATURE}", f"committer {SIGNATURE}", "", message]
    return _identity("commit", "\n".join(lines).encode())


@dataclass
class Commit:
    revision: str
    parent: str | None
    message: str
    author: Human
    ago: float


@dataclass
class Change:
    number: int
    title: str
    base: str
    head: str
    author: Human = field(default_factory=Human)
    ago: float = 1
    body: str = ""
    remarks: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Repository:
    name: str
    commits: dict[str, dict[str, bytes]] = field(default_factory=dict)
    log: dict[str, Commit] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    changes: dict[int, Change] = field(default_factory=dict)

    def commit(
        self,
        files: dict[str, bytes],
        message: str,
        parent: str | None = None,
        author: Human | None = None,
        ago: float = 0,
    ) -> str:
        revision = commit_id(files, message, parent)
        self.commits[revision] = dict(files)
        self.log[revision] = Commit(revision, parent, message, author or Human(), ago)
        return revision

    def resolve(self, ref: str) -> str | None:
        return ref if ref in self.commits else self.branches.get(ref)

    def blob(self, digest: str) -> bytes | None:
        for files in self.commits.values():
            for data in files.values():
                if blob_id(data) == digest:
                    return data
        return None

    def touched(self, revision: str) -> dict[str, str]:
        """What a commit did to each file: ``added``, ``modified`` or ``removed``."""
        now = self.commits[revision]
        before = self.commits.get(self.log[revision].parent or "", {})
        done = {}
        for path in sorted({*now, *before}):
            if now.get(path) != before.get(path):
                done[path] = (
                    "added" if path not in before else "removed" if path not in now else "modified"
                )
        return done

    def history(self, revision: str, path: str = "") -> Iterator[Commit]:
        """Commits from a revision back, or those that touched a file or folder."""
        current: str | None = revision
        while current:
            commit = self.log[current]
            if not path or any(
                name == path or name.startswith(path + "/") for name in self.touched(current)
            ):
                yield commit
            current = commit.parent


def _read(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _past(
    folder: Path, main: dict[str, bytes], told: list[dict[str, Any]]
) -> list[dict[str, bytes]]:
    """The files after each commit, by going back from what they are now."""
    states = [main]
    for commit in reversed(told[1:]):
        files = dict(states[0])
        for path, before in commit.get("before", {}).items():
            if before is None:
                files.pop(path)
            elif isinstance(before, int):
                files[path] = (folder / f"change-{before}" / "files" / path).read_bytes()
            else:
                files[path] = before.encode()
        states.insert(0, files)
    return states


def load_shop(root: Path = SHOP) -> dict[str, Repository]:
    company = load_company()
    people = company["people"]
    found = {}
    for folder in sorted(path for path in root.iterdir() if path.is_dir()):
        repository = Repository(folder.name)
        main = _read(folder / "main")
        told = company["commits"].get(folder.name) or [
            {"message": f"Start {folder.name}", "who": "marcus", "ago": 300}
        ]
        base = None
        for commit, files in zip(told, _past(folder, main, told), strict=True):
            author, message = people[commit["who"]], commit["message"].strip()
            base = repository.commit(files, message, base, author, commit["ago"])
        assert base
        repository.branches["main"] = base
        discussed = company["changes"].get(folder.name, {})
        for change in sorted(folder.glob("change-*")):
            number = int(change.name.removeprefix("change-"))
            about = yaml.safe_load((change / "change.yaml").read_text("utf-8"))
            files = main | (_read(change / "files") if (change / "files").is_dir() else {})
            for path in about.get("delete", []):
                files.pop(path)
            said = discussed.get(number, {"who": "marcus", "ago": 2})
            author, ago = people[said["who"]], said["ago"]
            head = repository.commit(files, about["title"], base, author, ago)
            repository.branches[f"change/{number}"] = head
            remarks = [row | {"who": people[row["who"]]} for row in said.get("remarks", [])]
            repository.changes[number] = Change(
                number, about["title"], base, head, author, ago, said.get("body", ""), remarks
            )
        found[repository.name] = repository
    return found

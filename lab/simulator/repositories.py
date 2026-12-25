"""Synthetic repositories with real Git blob identities and numbered changes."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SHOP = Path(__file__).parent.parent / "shop"


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def commit_id(files: dict[str, bytes], note: str) -> str:
    listing = "".join(f"{path}\0{blob_id(data)}\n" for path, data in sorted(files.items()))
    return hashlib.sha1((note + listing).encode(), usedforsecurity=False).hexdigest()


@dataclass
class Change:
    number: int
    title: str
    base: str
    head: str


@dataclass
class Repository:
    name: str
    commits: dict[str, dict[str, bytes]] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    changes: dict[int, Change] = field(default_factory=dict)

    def commit(self, files: dict[str, bytes], note: str) -> str:
        revision = commit_id(files, note)
        self.commits[revision] = dict(files)
        return revision

    def resolve(self, ref: str) -> str | None:
        return ref if ref in self.commits else self.branches.get(ref)

    def blob(self, digest: str) -> bytes | None:
        for files in self.commits.values():
            for data in files.values():
                if blob_id(data) == digest:
                    return data
        return None


def _read(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def load_shop(root: Path = SHOP) -> dict[str, Repository]:
    found = {}
    for folder in sorted(path for path in root.iterdir() if path.is_dir()):
        repository = Repository(folder.name)
        main = _read(folder / "main")
        base = repository.commit(main, "main")
        repository.branches["main"] = base
        for change in sorted(folder.glob("change-*")):
            number = int(change.name.removeprefix("change-"))
            about = yaml.safe_load((change / "change.yaml").read_text("utf-8"))
            files = main | (_read(change / "files") if (change / "files").is_dir() else {})
            for path in about.get("delete", []):
                files.pop(path)
            head = repository.commit(files, change.name)
            repository.branches[f"change/{number}"] = head
            repository.changes[number] = Change(number, about["title"], base, head)
        found[repository.name] = repository
    return found

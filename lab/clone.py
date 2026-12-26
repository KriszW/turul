"""A checkout of a synthetic repository, as if somebody had cloned it from its host."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .environment import LabError
from .simulator.repositories import SIGNATURE, Repository, load_shop


def _git(folder: Path, *arguments: str, data: bytes | None = None) -> None:
    try:
        done = subprocess.run(
            ["git", *arguments], cwd=folder, input=data, capture_output=True, check=False
        )
    except FileNotFoundError:
        raise LabError("Git is not installed, or not on the PATH") from None
    if done.returncode:
        raise LabError(f"git {arguments[0]}: {done.stderr.decode(errors='replace').strip()}")


def _told(repository: Repository) -> bytes:
    """Every commit in the words of ``git fast-import``, parents first."""
    marks: dict[str, int] = {}
    told = b""
    for mark, (revision, commit) in enumerate(repository.log.items(), 1):
        marks[revision] = mark
        message = commit.message.encode()
        told += f"commit refs/lab/{mark}\nmark :{mark}\n".encode()
        told += f"author {SIGNATURE}\ncommitter {SIGNATURE}\n".encode()
        told += b"data %d\n%b\n" % (len(message), message)
        if commit.parent:
            told += b"from :%d\n" % marks[commit.parent]
        told += b"deleteall\n"
        for path, data in repository.commits[revision].items():
            told += f"M 100644 inline {path}\ndata {len(data)}\n".encode() + data + b"\n"
    return told


def clone(name: str, folder: Path) -> None:
    """Its commits have the identities that the simulated host tells."""
    shop = load_shop()
    if name not in shop:
        raise LabError(f"there is no repository {name}, only {', '.join(shop)}")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise LabError(f"{folder} exists already")
    repository = shop[name]
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "--quiet", "--initial-branch=main")
    _git(folder, "config", "core.autocrlf", "false")
    _git(folder, "fast-import", "--quiet", data=_told(repository))
    # Git refuses an identity that it does not have, so a wrong one cannot stay unnoticed.
    for branch, revision in repository.branches.items():
        _git(folder, "update-ref", f"refs/remotes/origin/{branch}", revision)
    for mark in range(1, len(repository.log) + 1):
        _git(folder, "update-ref", "-d", f"refs/lab/{mark}")
    _git(folder, "reset", "--quiet", "--hard", repository.branches["main"])

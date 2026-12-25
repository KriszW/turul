"""Perforce through the official ``p4`` client, one isolated process per command."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from typing import Any

from pydantic import Field

from ..errors import Conflict, Denied, Invalid, NotFound, Unavailable
from .sdk import BasicCredential, Change, FileEntry, Options, SourceProvider, need, pick, register

DENIED = ("password", "session has expired", "not logged in", "don't have permission", "protected")


class PerforceOptions(Options):
    port: str = Field(pattern=r"^ssl:[A-Za-z0-9.-]+:\d{1,5}$")
    fingerprint: str = Field(pattern=r"^([0-9A-F]{2}:){19,31}[0-9A-F]{2}$")
    path: str = Field(pattern=r"^//[A-Za-z0-9_.-]+(/[A-Za-z0-9_. -]+)*$")


@register
class Perforce(SourceProvider):
    """Revisions are changelists. ``=12@10`` is shelved change 12 applied over change 10.

    Shelved content can be replaced in place, so its digest is part of each entry and is
    confirmed again after a file was read.
    """

    kind = "perforce"
    options_model = PerforceOptions
    accepts = ("basic",)

    @property
    def default_ref(self) -> str:
        return "head"

    def _run(self, *args: str, raw: bool = False) -> Any:
        credential = self.env.credential
        assert isinstance(credential, BasicCredential)
        with tempfile.TemporaryDirectory(prefix="turul-p4-") as home:
            environment = {
                key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ
            } | {
                "HOME": home,
                "USERPROFILE": home,
                "P4PORT": self.options.port,
                "P4USER": credential.username,
                "P4PASSWD": credential.password.get_secret_value(),
                "P4TRUST": os.path.join(home, "trust"),
                "P4TICKETS": os.path.join(home, "tickets"),
                "P4ENVIRO": os.path.join(home, "enviro"),
                "P4CONFIG": "",
            }
            mode = [] if raw else ["-ztag", "-Mj"]
            trusted = self._process(["trust", "-i", self.options.fingerprint], environment, home)
            if trusted.returncode:
                raise Unavailable("the Perforce server fingerprint could not be installed")
            answer = self._process([*mode, *args], environment, home)
        if raw:
            if answer.returncode:
                self._fail(answer.stderr.decode("utf-8", "replace"))
            return answer.stdout
        rows = []
        for line in answer.stdout.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                raise Unavailable("Perforce returned an unexpected answer") from None
            if "severity" in row:
                if int(pick(row, "severity", default=3)) >= 3:
                    self._fail(str(pick(row, "data", default="")))
                continue
            rows.append(row)
        if answer.returncode:
            self._fail(answer.stderr.decode("utf-8", "replace"))
        return rows

    def _process(self, args: list[str], environment: dict[str, str], home: str) -> Any:
        try:
            return subprocess.run(  # noqa: S603
                [self.env.p4_path, *args],
                capture_output=True,
                timeout=120,
                env=environment,
                cwd=home,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise Unavailable("Perforce cannot be reached") from None

    @staticmethod
    def _fail(text: str) -> None:
        if any(marker in text.lower() for marker in DENIED):
            raise Denied("the linked account cannot read this depot path", "upstream_denied")
        raise Unavailable("Perforce rejected a request")

    @property
    def _scope(self) -> str:
        return self.options.path + "/..."

    def resolve(self, ref: str) -> str:
        ref = ref.removeprefix("@")
        if ref.startswith("="):
            number, _, base = ref[1:].partition("@")
            if not number.isdigit():
                raise NotFound("the shelved change does not exist")
            rows = self._run("describe", "-S", "-s", number)
            if not any(key.startswith("depotFile") for row in rows for key in row):
                raise NotFound("the shelved change is missing or empty")
            return f"={number}@{base or self.resolve('head')}"
        at = "" if ref == "head" else f"@{ref}"
        rows = self._run("changes", "-m1", "-s", "submitted", self._scope + at)
        if not rows:
            raise NotFound("the revision does not exist")
        return need(rows[0], "change")

    def common(self, base: str, head: str) -> str:
        return base

    def change(self, number: int) -> Change:
        rows = self._run("describe", "-S", "-s", str(number))
        if not rows:
            raise NotFound("the change does not exist")
        title = (str(pick(rows[0], "desc", default="")).splitlines() or [""])[0]
        if pick(rows[0], "status") == "submitted":
            return Change(self.resolve(str(number - 1)), str(number), title)
        base = self.resolve("head")
        return Change(base, self.resolve(f"={number}@{base}"), title)

    def files(self, revision: str) -> list[FileEntry]:
        if not revision.startswith("="):
            return self._listing(revision)
        number, _, base = revision[1:].partition("@")
        merged = {entry.path: entry for entry in self._listing(base)}
        for row in self._run("fstat", "-Ol", "-Rs", "-e", number, self._scope):
            if "depotFile" not in row:
                continue
            path = self._relative(need(row, "depotFile"))
            if "delete" in str(pick(row, "action", default="")):
                merged.pop(path, None)
            else:
                merged[path] = FileEntry(path, f"shelf:{number}:{need(row, 'digest')}")
        return list(merged.values())

    def _listing(self, change: str) -> list[FileEntry]:
        rows = self._run("fstat", "-Ol", f"{self._scope}@{change}")
        found = []
        for row in rows:
            if "depotFile" not in row or "delete" in str(pick(row, "headAction", default="")):
                continue
            path = self._relative(need(row, "depotFile"))
            version = f"{need(row, 'headRev')}:{pick(row, 'digest', default='')}"
            size = str(pick(row, "fileSize", default=""))
            found.append(FileEntry(path, version, int(size) if size.isdigit() else None))
        return found

    def _relative(self, depot: str) -> str:
        prefix = self.options.path + "/"
        if not depot.startswith(prefix):
            raise Unavailable("Perforce listed a file outside the configured path")
        return depot[len(prefix) :]

    def read(self, revision: str, entry: FileEntry) -> bytes:
        if any(char in entry.path for char in "\r\n\0"):
            raise Invalid("a depot path contains control characters")
        path = f"{self.options.path}/{entry.path}"
        if not entry.digest.startswith("shelf:"):
            return self._run("print", "-q", f"{path}#{entry.digest.split(':')[0]}", raw=True)
        _, number, digest = entry.digest.split(":")
        data = self._run("print", "-q", f"{path}@={number}", raw=True)
        rows = self._run("fstat", "-Ol", "-Rs", "-e", number, path)
        if digest not in [pick(row, "digest", default="") for row in rows]:
            raise Conflict(f"shelved change {number} was replaced. Submit it again", "replaced")
        return data

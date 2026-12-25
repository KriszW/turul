"""Perforce through the official ``p4`` client, one isolated process per command."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import timedelta
from typing import Any

from pydantic import Field

from ..contracts import Fact, Party
from ..errors import Conflict, Denied, Invalid, NotFound, Refused, Unavailable
from .sdk import (
    MAX_LISTED,
    BasicCredential,
    Change,
    FileEntry,
    History,
    Options,
    SourceProvider,
    moment,
    need,
    party,
    pick,
    register,
)

ENDED = ("password", "session has expired", "not logged in", "please login")
DENIED = (
    *ENDED,
    "don't have permission",
    "has not been enabled",
    "protected namespace",
    "protections table",
)
# Perforce writes these characters of a file name as escapes, in both directions.
ESCAPES = {"%": "%25", "@": "%40", "#": "%23", "*": "%2A"}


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
            # Reading a protected file is not an error for p4: only this text tells.
            if answer.returncode or answer.stderr:
                self._fail(answer.stderr.decode("utf-8", "replace"))
            return answer.stdout
        rows = []
        for line in answer.stdout.decode("utf-8", "replace").split("\n"):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise Unavailable("Perforce returned an unexpected answer") from None
            if "severity" in row:
                text = str(pick(row, "data", default=""))
                if int(pick(row, "severity", default=3)) >= 3 or self._denied(text):
                    self._fail(text)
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
    def _denied(text: str) -> bool:
        return any(marker in text.lower() for marker in DENIED)

    def _fail(self, text: str) -> None:
        if any(marker in text.lower() for marker in ENDED):
            raise Refused
        if self._denied(text):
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
            if not self._shelf(number):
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
        if not self._described(rows):
            raise NotFound("the change has no files here")
        title = (str(pick(rows[0], "desc", default="")).splitlines() or [""])[0]
        if pick(rows[0], "status") == "submitted":
            return Change(self.resolve(str(number - 1)), str(number), title)
        base = self.resolve("head")
        return Change(base, self.resolve(f"={number}@{base}"), title)

    def history(self, query: History) -> list[Fact]:
        path = "".join(ESCAPES.get(character, character) for character in query.path.strip("/"))
        if any(char in path for char in "\r\n\0") or ".." in path.split("/"):
            raise Invalid("this is not a path in the repository")
        # A path can be a file or a folder. Dates are in the time zone of the server, which is
        # not known here, so ask for a day more on both sides and compare the exact times.
        places = [f"{self.options.path}/{path}", f"{self.options.path}/{path}/..."]
        day = timedelta(days=1)
        since = f"{query.since - day:%Y/%m/%d}" if query.since else "1970/01/01"
        until = f"@{query.until + day:%Y/%m/%d}" if query.until else "#head"
        limited = [
            f"{place}@{since},{until}" if query.since or query.until else place
            for place in (places if path else [self._scope])
        ]
        most = MAX_LISTED if query.since or query.until else min(query.most, MAX_LISTED)
        rows = self._run("changes", "-l", f"-m{most}", "-s", "submitted", *limited)
        if not rows:
            # Perforce answers the same for a place without changes and one that is not allowed.
            self.resolve("head")
        found = []
        for row in rows:
            at = moment(pick(row, "time"))
            if (at and query.since and at < query.since) or (
                at and query.until and at > query.until
            ):
                continue
            found.append(row)
        found = found[: query.most]
        people = self._people({str(pick(row, "user", default="")) for row in found})
        return [self._change(row, people) for row in found]

    def commit(self, revision: str) -> Fact:
        if not revision.isdecimal():
            raise NotFound("the change does not exist")
        rows = self._run("describe", "-s", revision)
        files = self._described(rows)
        if not files or pick(rows[0], "status") != "submitted":
            raise NotFound("the change does not exist here")
        people = self._people({str(pick(rows[0], "user", default=""))})
        return self._change(rows[0], people, [f"{action} {path}" for path, action, _ in files])

    def discussion(self, number: int) -> Fact:
        rows = self._run("describe", "-S", "-s", str(number))
        if not self._described(rows):
            raise NotFound("the change has no files here")
        title, _, body = str(pick(rows[0], "desc", default="")).strip().partition("\n")
        user = str(pick(rows[0], "user", default=""))
        who = self._people({user}).get(user, party("author", user))
        state = str(pick(rows[0], "status", default=""))
        at = moment(pick(rows[0], "time"))
        return self.talked(number, title, state, who, at, body, [])

    def _change(self, row: Any, people: dict[str, list[Party]], files: Any = None) -> Fact:
        user = str(pick(row, "user", default=""))
        return self.told(
            need(row, "change"),
            str(pick(row, "desc", default="")),
            people.get(user, party("author", user)),
            moment(pick(row, "time")),
            files=files,
        )

    def _people(self, users: set[str]) -> dict[str, list[Party]]:
        """Names and addresses of users. Not everybody may read them, and that is fine."""
        names = sorted(user for user in users if user and not user.startswith("-"))
        if not names:
            return {}
        try:
            rows = self._run("users", *names)
        except (Denied, Unavailable):
            return {}
        return {
            user: party("author", pick(row, "FullName") or user, user, pick(row, "Email"))
            for row in rows
            if (user := str(pick(row, "User", default="")))
        }

    def _described(self, rows: list[dict[str, Any]]) -> list[tuple[str, str, FileEntry]]:
        """The name, action and entry of each file that a description lists in this path."""
        found = []
        for row in rows:
            for key, depot in row.items():
                number = key.removeprefix("depotFile")
                if number == key or not str(depot).startswith(self.options.path + "/"):
                    continue
                path = self._relative(str(depot))
                size = str(pick(row, f"fileSize{number}", default=""))
                digest = str(pick(row, f"digest{number}", default=""))
                entry = FileEntry(path, digest, int(size) if size.isdigit() else None)
                found.append((path, str(pick(row, f"action{number}", default="")), entry))
        return found

    def _shelf(self, number: str) -> dict[str, FileEntry | None]:
        """Shelved files, None for a deleted one. ``fstat`` has no digest for added files."""
        found: dict[str, FileEntry | None] = {}
        rows = self._run("describe", "-S", "-s", number)
        for path, action, entry in self._described(rows):
            if "delete" in action:
                found[path] = None
            elif not entry.digest:
                raise Unavailable("Perforce did not identify the content of a shelved file")
            else:
                found[path] = FileEntry(path, f"shelf:{number}:{entry.digest}", entry.size)
        return found

    def files(self, revision: str) -> list[FileEntry]:
        if not revision.startswith("="):
            return self._listing(revision)
        number, _, base = revision[1:].partition("@")
        merged = {entry.path: entry for entry in self._listing(base)}
        for path, entry in self._shelf(number).items():
            if entry is None:
                merged.pop(path, None)
            else:
                merged[path] = entry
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
        name = depot[len(prefix) :]
        for character, escape in reversed(ESCAPES.items()):
            name = name.replace(escape, character)
        return name

    def read(self, revision: str, entry: FileEntry) -> bytes:
        if any(char in entry.path for char in "\r\n\0"):
            raise Invalid("a depot path contains control characters")
        name = "".join(ESCAPES.get(character, character) for character in entry.path)
        path = f"{self.options.path}/{name}"
        if not entry.digest.startswith("shelf:"):
            return self._print(f"{path}#{entry.digest.split(':')[0]}")
        number = entry.digest.split(":")[1]
        data = self._print(f"{path}@={number}")
        now = self._shelf(number).get(entry.path)
        if now is None or now.digest != entry.digest:
            raise Conflict(f"shelved change {number} was replaced. Submit it again", "replaced")
        return data

    def _print(self, path: str) -> bytes:
        # -K leaves keywords such as $Revision$ alone, which would look like edits.
        return self._run("print", "-q", "-K", path, raw=True)

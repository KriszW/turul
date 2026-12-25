"""The Perforce adapter against a real, disposable Perforce server."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from datetime import timedelta
from pathlib import Path

import pytest

from tests.conftest import basic
from turul.errors import Conflict, Denied, NotFound, TurulError, Unavailable
from turul.providers.sdk import Change, History

P4D = os.environ.get("TURUL_TEST_P4D")
P4 = os.environ.get("TURUL_P4_PATH", "p4")
PASSWORD = "Synthetic-Passw0rd"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not P4D, reason="set TURUL_TEST_P4D to a p4d program"),
]

PROTECTIONS = """Protections:
\tsuper user admin * //...
\tread user alice * //depot/...
\tread user bob * //depot/other/...
"""


class Depot:
    """A server with TLS, and an administrator who submits and shelves changes."""

    def __init__(self, folder: Path, unicode: bool):
        self.root, keys, self.client = folder / "root", folder / "keys", folder / "client"
        for path in (self.root, keys, self.client):
            path.mkdir(parents=True)
        keys.chmod(0o700)
        with socket.create_server(("127.0.0.1", 0)) as free:
            self.port = f"ssl:127.0.0.1:{free.getsockname()[1]}"
        self.server_env = os.environ | {"P4SSLDIR": str(keys)}
        self._server("-Gc")
        self.fingerprint = self._server("-Gf").split("Fingerprint:")[1].split()[0]
        if unicode:
            self._server("-xi")
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.client),
            "P4PORT": self.port,
            "P4USER": "admin",
            "P4CLIENT": "work",
            "P4TRUST": str(self.client / ".trust"),
            "P4TICKETS": str(self.client / ".tickets"),
        }
        if unicode:
            self.env["P4CHARSET"] = "utf8"
        self.process = subprocess.Popen(
            [P4D, "-r", str(self.root), "-p", self.port, "-L", "log", "-J", "journal"],
            env=self.server_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._prepare()

    def _server(self, *args: str) -> str:
        command = [P4D, "-r", str(self.root), *args]
        answer = subprocess.run(command, env=self.server_env, capture_output=True, text=True)
        assert answer.returncode == 0, answer.stdout + answer.stderr
        return answer.stdout

    def p4(self, *args: str, text: str = "", user: str = "admin") -> str:
        answer = subprocess.run(
            [P4, "-u", user, *args],
            input=text.encode(),
            env=self.env,
            cwd=self.client,
            capture_output=True,
        )
        assert answer.returncode == 0, (args, answer.stdout, answer.stderr)
        return answer.stdout.decode("utf-8", "replace")

    def _prepare(self) -> None:
        deadline = time.monotonic() + 20
        while True:
            try:
                self.p4("trust", "-i", self.fingerprint)
                self.p4("info")
                break
            except AssertionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        for name in ("admin", "alice", "bob"):
            form = f"User: {name}\nEmail: {name}@example.test\nFullName: {name}\n"
            self.p4("user", "-i", "-f", text=form)
        self.p4(
            "client",
            "-i",
            text=f"Client: work\nRoot: {self.client}\nView: //depot/... //work/...\n",
        )
        self.p4("protect", "-i", text=PROTECTIONS)
        for name in ("alice", "bob", "admin"):
            self.p4("passwd", name, text=f"{PASSWORD}\n{PASSWORD}\n")
            self.p4("login", user=name, text=f"{PASSWORD}\n")
        self.p4("configure", "set", "security=3")
        self.p4("login", text=f"{PASSWORD}\n")

    def ticket(self, user: str) -> str:
        return self.p4("login", "-p", user=user, text=f"{PASSWORD}\n").split()[-1]

    def write(self, path: str, data: bytes) -> str:
        target = self.client / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.chmod(0o600)
        target.write_bytes(data)
        return str(target)

    def submit(self, text: str) -> int:
        answer = self.p4("submit", "-d", text)
        return int(answer.split("Change ")[-1].split()[0])

    def close(self) -> None:
        self.process.terminate()
        self.process.wait(20)


@pytest.fixture(scope="module", params=[False, True], ids=["plain", "unicode"])
def depot(request, tmp_path_factory):
    found = Depot(tmp_path_factory.mktemp("p4"), request.param)
    try:
        found.p4("add", found.write("ledger/a.py", b"one = 1\n"))
        found.p4("add", "-t", "text+k", found.write("ledger/keys.py", b"# $Revision$\n"))
        found.p4("add", found.write("ledger/gone.py", b"old = 1\n"))
        found.p4("add", "-f", found.write("ledger/odd @#%.py", b"odd = 1\n"))
        found.p4("add", found.write("other/b.py", b"other = 1\n"))
        found.first = found.submit("Start")
        found.p4("edit", found.write("ledger/a.py", b"one = 1\n"))
        found.write("ledger/a.py", "one = 2  # \u00e9\n".encode())
        found.p4("edit", str(found.client / "ledger/keys.py"))
        found.p4("delete", str(found.client / "ledger/gone.py"))
        found.second = found.submit("Raise one\n\nMore words")
        yield found
    finally:
        found.close()


@pytest.fixture
def source(depot, connect):
    def open_as(user="alice", password=None, **options):
        values = {"port": depot.port, "fingerprint": depot.fingerprint, "path": "//depot/ledger"}
        secret = password or depot.ticket(user)
        return connect("perforce", values | options, credential=basic(user, secret), p4_path=P4)

    return open_as


@pytest.fixture
def shelf(depot):
    number = depot.p4("change", "-o").replace("<enter description here>", "Shelved work")
    change = depot.p4("change", "-i", text=number).split()[1]
    depot.p4("edit", "-c", change, str(depot.client / "ledger/a.py"))
    depot.write("ledger/a.py", b"one = 3\n")
    depot.p4("add", "-c", change, depot.write("ledger/new.py", b"new = 1\n"))
    depot.p4("shelve", "-c", change)
    yield int(change)
    depot.p4("shelve", "-d", "-c", change)
    depot.p4("revert", "-c", change, "//...")
    depot.p4("change", "-d", change)


def test_a_submitted_change_is_read_at_its_revisions(depot, source):
    provider = source()
    provider.check()
    change = provider.change(depot.second)
    assert change == Change(str(depot.first), str(depot.second), "Raise one")
    before = {entry.path: entry for entry in provider.files(change.base)}
    after = {entry.path: entry for entry in provider.files(change.head)}
    assert set(before) == {"a.py", "keys.py", "gone.py", "odd @#%.py"}
    assert set(after) == set(before) - {"gone.py"}
    assert provider.read(change.base, before["a.py"]) == b"one = 1\n"
    assert provider.read(change.head, after["a.py"]) == "one = 2  # \u00e9\n".encode()
    assert provider.read(change.head, after["odd @#%.py"]) == b"odd = 1\n"
    assert after["odd @#%.py"] == before["odd @#%.py"]


def test_submitted_changes_are_the_history(depot, source):
    provider = source()
    second, first = provider.history(History())
    assert (second.reference, second.title) == (f"commit {depot.second}", "Raise one")
    assert (first.reference, first.title) == (f"commit {depot.first}", "Start")
    assert second.people[0].name == "admin" and second.at and second.at >= first.at
    assert [fact.title for fact in provider.history(History(path="gone.py", most=1))] == [
        "Raise one"
    ]
    assert len(provider.history(History(path="odd @#%.py"))) == 1
    assert len(provider.history(History(since=first.at, until=second.at))) == 2
    later = second.at + timedelta(hours=1)
    assert provider.history(History(since=later)) == []
    assert provider.history(History(path="no-such-file.py")) == []


def test_a_change_is_opened_with_its_text_and_files(depot, source, shelf):
    provider = source()
    whole = provider.item(f"commit {depot.second}")
    assert whole.text.startswith("Raise one\n\nMore words\n\nFiles:\n")
    files = set(whole.text.partition("Files:\n")[2].splitlines())
    assert files == {"edit a.py", "edit keys.py", "delete gone.py"}
    proposed = provider.item(f"change {shelf}")
    assert (proposed.title, proposed.attributes["state"]) == ("Shelved work", "pending")
    for missing in (f"commit {shelf}", "commit 999999", "change 999999"):
        with pytest.raises(NotFound):
            provider.item(missing)


def test_expanded_keywords_do_not_look_like_edits(depot, source):
    provider = source()
    texts = set()
    for revision in (depot.first, depot.second):
        entries = {entry.path: entry for entry in provider.files(str(revision))}
        texts.add(provider.read(str(revision), entries["keys.py"]))
    assert texts == {b"# $Revision$\n"}


def test_a_shelved_change_is_laid_over_its_base(depot, source, shelf):
    provider = source()
    change = provider.change(shelf)
    assert change == Change(str(depot.second), f"={shelf}@{depot.second}", "Shelved work")
    files = {entry.path: entry for entry in provider.files(change.head)}
    assert {"a.py", "new.py", "keys.py"} <= set(files)
    assert provider.read(change.head, files["a.py"]) == b"one = 3\n"
    assert provider.read(change.head, files["new.py"]) == b"new = 1\n"
    depot.write("ledger/a.py", b"one = 4\n")
    depot.p4("shelve", "-f", "-c", str(shelf))
    with pytest.raises(Conflict):
        provider.read(change.head, files["a.py"])


def test_a_user_without_access_sees_nothing(depot, source, shelf):
    provider = source("bob")
    for attempt in (
        provider.check,
        lambda: provider.change(depot.second),
        lambda: provider.change(shelf),
        lambda: provider.history(History()),
        lambda: provider.item(f"commit {depot.second}"),
        lambda: provider.item(f"change {shelf}"),
        lambda: provider.files(str(depot.second)),
        lambda: provider.files(f"={shelf}@{depot.second}"),
    ):
        with pytest.raises((Denied, NotFound)):
            attempt()
    readable = source("bob", path="//depot/other")
    assert [entry.path for entry in readable.files(str(depot.first))] == ["b.py"]


def test_bad_sign_ins_are_denied(depot, source):
    for secret in ("0" * 32, PASSWORD + "x"):
        with pytest.raises(Denied):
            source("alice", secret).check()
    with pytest.raises(Denied):
        source("nobody", "0" * 32).check()


def test_an_expired_ticket_is_denied(depot, source):
    provider = source()
    provider.check()
    depot.p4("logout", "-a", user="alice")
    with pytest.raises(Denied):
        provider.check()
    depot.p4("login", user="alice", text=f"{PASSWORD}\n")


def test_missing_revisions_are_not_found(source):
    provider = source()
    for missing in ("0", "=999999"):
        with pytest.raises(NotFound):
            provider.resolve(missing)
    with pytest.raises(NotFound):
        provider.change(999999)


def test_another_server_at_the_same_address_is_refused(source):
    with pytest.raises(Unavailable):
        source(fingerprint=":".join(["AB"] * 20)).check()


def test_errors_do_not_repeat_what_the_server_said(source):
    with pytest.raises(TurulError) as error:
        source("alice", "0" * 32).check()
    assert "alice" not in str(error.value) and "0000" not in str(error.value)

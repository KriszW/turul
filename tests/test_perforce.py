"""Perforce adapter tests against recorded ``p4 -ztag -Mj`` output."""

import json
import subprocess

import pytest
from pydantic import ValidationError

from tests.conftest import basic
from turul.errors import Conflict, Denied, NotFound, Unavailable
from turul.providers.perforce import Perforce

OPTIONS = {
    "port": "ssl:perforce.example:1666",
    "fingerprint": ":".join(["AB"] * 20),
    "path": "//depot/ledger",
}


def lines(*rows):
    return "\n".join(json.dumps(row) for row in rows).encode()


def shelved(name, digest, number=0, action="edit"):
    row = {f"depotFile{number}": f"//depot/ledger/{name}", f"action{number}": action}
    return row | ({f"digest{number}": digest, f"fileSize{number}": "3"} if digest else {})


def file(name, revision, digest, action="edit"):
    return {
        "depotFile": f"//depot/ledger/{name}",
        "headRev": revision,
        "headAction": action,
        "digest": digest,
        "fileSize": "3",
    }


ANSWERS = {
    "changes -m1 -s submitted //depot/ledger/...": lines({"change": "12"}),
    "changes -m1 -s submitted //depot/ledger/...@11": lines({"change": "11"}),
    "changes -m1 -s submitted //depot/ledger/...@1": lines(
        {"data": "no such changelist", "severity": 2, "generic": 17}
    ),
    "describe -S -s 12": lines(
        {"change": "12", "status": "submitted", "desc": "Fix\nmore"} | shelved("a.py", "AA")
    ),
    "describe -S -s 20": lines(
        {"change": "20", "status": "pending", "desc": "Shelved"}
        | shelved("a.py", "CC")
        | shelved("b.py", "", 1, "delete")
        | shelved("c.py", "DD", 2, "add")
        | {"depotFile3": "//depot/other/x.py", "action3": "edit", "digest3": "FF"}
    ),
    "describe -S -s 21": lines({"change": "21", "status": "pending", "desc": "Nothing shelved"}),
    "describe -S -s 22": lines(
        {"change": "22", "status": "pending", "depotFile0": "//depot/other/x.py", "digest0": "A"}
    ),
    "describe -S -s 23": lines({"change": "23"} | shelved("a.py", "")),
    "fstat -Ol //depot/ledger/...@12": lines(
        file("a.py", "2", "AA"), file("b.py", "1", "BB"), file("gone.py", "3", "", "delete")
    ),
    "fstat -Ol //depot/ledger/...@13": lines(
        {"data": "//depot/ledger/...@13 - protected namespace - access denied.", "severity": 2}
    ),
    "print -q -K //depot/ledger/a.py#2": b"one",
    "print -q -K //depot/ledger/a.py@=20": b"two",
}


@pytest.fixture
def depot(connect, monkeypatch):
    commands = []

    def process(self, args, environment, home):
        commands.append((args, environment))
        if args[0] == "trust":
            return subprocess.CompletedProcess(args, 0, b"", b"")
        key = " ".join(arg for arg in args if arg not in ("-ztag", "-Mj"))
        if key not in ANSWERS:
            denied = lines({"data": "You don't have permission for this operation", "severity": 3})
            return subprocess.CompletedProcess(args, 1, denied, b"")
        return subprocess.CompletedProcess(args, 0, ANSWERS[key], b"")

    monkeypatch.setattr(Perforce, "_process", process)
    provider = connect("perforce", OPTIONS, credential=basic("alice", "ticket-value"))
    provider.commands = commands
    return provider


def test_submitted_revisions_are_pinned_changelists(depot):
    depot.check()
    change = depot.change(12)
    assert (change.base, change.head, change.title) == ("11", "12", "Fix")
    files = {entry.path: entry for entry in depot.files("12")}
    assert set(files) == {"a.py", "b.py"}
    assert depot.read("12", files["a.py"]) == b"one"


def test_shelved_changes_overlay_a_pinned_base(depot):
    change = depot.change(20)
    assert (change.base, change.head) == ("12", "=20@12")
    assert depot.resolve("=20") == depot.resolve("@=20") == "=20@12"
    files = {entry.path: entry for entry in depot.files(change.head)}
    assert set(files) == {"a.py", "c.py"}
    assert files["a.py"].digest == "shelf:20:CC"
    assert depot.read(change.head, files["a.py"]) == b"two"


@pytest.mark.parametrize("now", [shelved("a.py", "EE"), {}], ids=["replaced", "removed"])
def test_a_shelf_that_was_replaced_after_pinning_is_refused(depot, monkeypatch, now):
    files = {entry.path: entry for entry in depot.files("=20@12")}
    row = {"change": "20", "status": "pending"} | now
    monkeypatch.setitem(ANSWERS, "describe -S -s 20", lines(row))
    with pytest.raises(Conflict, match="Submit it again"):
        depot.read("=20@12", files["a.py"])


def test_missing_and_denied_revisions_fail_closed(depot):
    for missing in ("1", "=21", "=22", "=x"):
        with pytest.raises(NotFound):
            depot.resolve(missing)
    for change in (21, 22):
        with pytest.raises(NotFound):
            depot.change(change)
    for denied in ("99", "13"):
        with pytest.raises(Denied):
            depot.files(denied)
    with pytest.raises(Unavailable):
        depot.files("=23@12")


def test_a_protected_file_is_not_an_empty_file(depot, monkeypatch):
    entry = {entry.path: entry for entry in depot.files("12")}["a.py"]
    refusal = b"//depot/ledger/a.py#2 - protected namespace - access denied."
    answer = subprocess.CompletedProcess([], 0, b"", refusal)
    monkeypatch.setattr(depot, "_process", lambda args, *_: answer if "print" in args else trusted)
    trusted = subprocess.CompletedProcess([], 0, b"", b"")
    with pytest.raises(Denied):
        depot.read("12", entry)


def test_the_ticket_travels_only_in_the_process_environment(depot):
    depot.files("12")
    for args, environment in depot.commands:
        assert "ticket-value" not in " ".join(args)
        assert environment["P4PASSWD"] == "ticket-value"
        assert environment["P4CONFIG"] == ""


def test_only_tls_servers_with_a_known_fingerprint_are_allowed(connect):
    for change in ({"port": "perforce.example:1666"}, {"fingerprint": "unknown"}, {"path": "//"}):
        with pytest.raises(ValidationError):
            connect("perforce", OPTIONS | change, credential=basic("alice", "x"))


def test_an_absent_client_is_reported_as_unavailable(connect):
    provider = connect(
        "perforce", OPTIONS, credential=basic("alice", "x"), p4_path="no-such-p4-binary"
    )
    with pytest.raises(Unavailable):
        provider.check()

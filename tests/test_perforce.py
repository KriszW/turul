"""Perforce adapter tests against recorded ``p4 -ztag -Mj`` output."""

import json
import subprocess
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from tests.conftest import basic
from turul.errors import Conflict, Denied, Invalid, NotFound, Unavailable
from turul.providers.perforce import Perforce
from turul.providers.sdk import History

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


def told(change, day, text, user="dkovacs"):
    at = int(datetime(2026, 3, day, 12, tzinfo=UTC).timestamp())
    return {"change": change, "time": str(at), "user": user, "status": "submitted", "desc": text}


DORA = {"User": "dkovacs", "FullName": "Dóra Kovács", "Email": "dora.kovacs@shop.example"}
SEVENTH = told("7", 7, "Write totals in one transaction\n\nThe ledger missed orders.\n")
EIGHTH = told("8", 8, "Round totals", "build")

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
    "changes -l -m20 -s submitted //depot/ledger/...": lines(EIGHTH, SEVENTH),
    "changes -l -m1 -s submitted //depot/ledger/a%23b.py //depot/ledger/a%23b.py/...": lines(
        SEVENTH
    ),
    "changes -l -m300 -s submitted //depot/ledger/...@2026/03/06,@2026/03/08": lines(
        EIGHTH, SEVENTH
    ),
    "changes -l -m20 -s submitted //depot/ledger/none //depot/ledger/none/...": b"",
    "users build dkovacs": lines(DORA),
    "users dkovacs": lines(DORA),
    "describe -s 7": lines(SEVENTH | shelved("a.py", "AA") | shelved("b.py", "BB", 1, "add")),
    "describe -s 20": lines({"change": "20", "status": "pending"} | shelved("a.py", "AA")),
    "describe -s 22": lines(
        {"change": "22", "status": "submitted", "depotFile0": "//depot/other/x.py", "digest0": "A"}
    ),
    "describe -S -s 7": lines(SEVENTH | shelved("a.py", "AA")),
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


def test_submitted_changes_are_the_history(depot):
    eighth, seventh = depot.history(History())
    assert (seventh.title, seventh.reference) == ("Write totals in one transaction", "commit 7")
    assert seventh.at == datetime(2026, 3, 7, 12, tzinfo=UTC)
    (dora,) = seventh.people
    assert (dora.name, dora.aliases) == ("Dóra Kovács", ["dkovacs", "dora.kovacs@shop.example"])
    # A user that the server does not describe keeps the name they have.
    assert [who.name for who in eighth.people] == ["build"]
    (found,) = depot.history(History(path="a#b.py", most=1))
    assert found.reference == "commit 7"
    assert depot.history(History(path="none")) == []


def test_history_compares_exact_times_whatever_zone_the_server_uses(depot):
    noon = datetime(2026, 3, 7, 12, tzinfo=UTC)
    (found,) = depot.history(History(since=noon, until=noon))
    assert found.reference == "commit 7"


def test_a_history_path_cannot_leave_the_depot_or_start_a_command(depot):
    for path in ("../other", "a/../../other", "a\nb", "a\0b"):
        with pytest.raises(Invalid):
            depot.history(History(path=path))
    with pytest.raises(Denied):
        depot.history(History(path="secret"))


def test_an_empty_history_of_a_hidden_depot_is_not_an_answer(depot, monkeypatch):
    monkeypatch.setitem(ANSWERS, "changes -l -m20 -s submitted //depot/ledger/...", b"")
    assert depot.history(History()) == []
    monkeypatch.setitem(ANSWERS, "changes -m1 -s submitted //depot/ledger/...", b"")
    with pytest.raises(NotFound):
        depot.history(History())


def test_people_that_may_not_be_read_do_not_hide_the_history(depot, monkeypatch):
    monkeypatch.delitem(ANSWERS, "users build dkovacs")
    assert [fact.people[0].name for fact in depot.history(History())] == ["build", "dkovacs"]


def test_a_submitted_change_is_opened_with_its_files(depot):
    whole = depot.item("commit 7")
    assert whole.text.endswith("The ledger missed orders.\n\nFiles:\nedit a.py\nadd b.py")
    assert whole.people[0].name == "Dóra Kovács"
    talk = depot.item("change 7")
    assert (talk.title, talk.text) == (
        "Write totals in one transaction",
        "The ledger missed orders.",
    )
    assert depot.item("change 20").attributes["state"] == "pending"
    # Pending, in another place, and no number at all.
    for missing in ("commit 20", "commit 22", "commit head", "commit -o", "change 22"):
        with pytest.raises(NotFound):
            depot.item(missing)
    with pytest.raises(Denied):
        depot.item("commit 99")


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

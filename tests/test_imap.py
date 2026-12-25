"""What is particular about IMAP: folders, ids, sizes, sign-in and servers that answer strangely."""

import re
import socket
import threading
from datetime import timedelta

import pytest
from pydantic import ValidationError

from lab.simulator.company import CANARIES
from lab.simulator.core import Stop
from lab.simulator.imap import Mailserver
from tests.conftest import basic
from tests.test_mail import QUESTION, about, moved, titles, write
from turul.errors import Denied, Invalid, NotFound, Refused, Unavailable
from turul.providers import imap
from turul.providers.imap import folder_name

HOST = {"host": "mail.shop.example"}
BOTH = HOST | {"folders": ["INBOX", "Sent"]}


@pytest.fixture(autouse=True)
def everything_is_there(sim):
    moved(sim, "imap")


@pytest.fixture
def own(connect):
    return connect("imap", HOST)


def commands(sim, verb):
    return [r.one("q") for r in sim.requests if r.path == f"/imap/{verb}"]


def answering(**answers):
    """A server that says exactly this. ``None`` hangs up, and ``TAG`` ends an answer."""
    known = {
        "CAPABILITY": "* CAPABILITY IMAP4rev1\r\nTAG OK done",
        "LOGOUT": "* BYE\r\nTAG OK done",
    }
    known |= dict.fromkeys(("LOGIN", "EXAMINE"), "TAG OK done") | answers

    def serve(far):
        with far, far.makefile("rb") as lines:
            far.sendall(b"* OK ready\r\n")
            for line in lines:
                tag, command, more = f"{line.decode().strip()} ".split(" ", 2)
                said = known[more.split(" ")[0] if command == "UID" else command]
                if said is None:
                    return
                far.sendall(f"{said}\r\n".replace("TAG", tag).encode())

    def connect(host, port):
        near, far = socket.socketpair()
        threading.Thread(target=serve, args=(far,), daemon=True).start()
        return near

    return connect


# --- folders and conversations -----------------------------------------------------


def test_a_conversation_is_put_together_from_all_folders(connect, sim):
    messages = sim.company["mail"]["refund-deadline"]["messages"]
    messages[1]["folder"] = "Sent"
    (part,) = connect("imap", HOST).search(about(QUESTION))
    (whole,) = connect("imap", BOTH).search(about(QUESTION))
    assert (part.attributes["messages"], whole.attributes["messages"]) == (2, 3)
    assert part.reference == whole.reference == "mail item/refund-deadline-0@mail.example"
    # It is still found by its last mail when the first one is in no folder that is read.
    messages[0]["folder"] = "Archive"
    assert connect("imap", BOTH).item(whole.reference).attributes["messages"] == 2


def test_a_mail_that_is_in_two_folders_is_shown_once(connect):
    mail = "Message-ID: <a@x>\r\nSubject: Twice\r\n\r\nx"
    server = answering(
        SEARCH="* SEARCH 1\r\nTAG OK done",
        FETCH=f"* 1 FETCH (UID 1 BODY[]<0> {{{len(mail)}}}\r\n{mail})\r\nTAG OK done",
    )
    assert connect("imap", BOTH, connect=server).item("mail item/a@x").attributes["messages"] == 1


def test_one_operation_is_one_session_that_changes_nothing(own, sim):
    own.search(about("Do customers get their orders on the islands?"))
    assert len(commands(sim, "login")) == len(commands(sim, "examine")) == 1
    asked = [command for command in commands(sim, "search") if "SUBJECT" in command]
    assert len(asked) == len({*asked}) >= 4
    used = {r.path.removeprefix("/imap/") for r in sim.requests}
    assert used <= {"capability", "login", "examine", "search", "fetch"}
    assert all("PEEK" in command for command in commands(sim, "fetch"))


def test_a_password_is_never_written_down(own, sim):
    own.check()
    assert commands(sim, "login") == ["LOGIN"]
    assert "imap-token" not in repr(sim.requests)


@pytest.mark.parametrize(
    ("name", "written"),
    [
        ("INBOX", '"INBOX"'),
        ("Sent Items", '"Sent Items"'),
        ("Törölt", '"T&APY-r&APY-lt"'),
        ("R&D", '"R&-D"'),
        ("日本語", '"&ZeVnLIqe-"'),
        ('a"b\\c', '"a\\"b\\\\c"'),
    ],
)
def test_folder_names_are_written_as_the_protocol_wants_them(name, written):
    assert folder_name(name) == written


@pytest.mark.parametrize(
    "wrong",
    [
        {"host": "mail.shop.example/x"},
        {"host": "user@mail.shop.example"},
        {"host": ""},
        {"port": 0},
        {"folders": []},
        {"folders": ["a\r\nb"]},
    ],
)
def test_options_name_a_server_and_folders(connect, wrong):
    with pytest.raises(ValidationError):
        connect("imap", HOST | wrong)


def test_a_folder_that_only_others_have_is_told_but_hides_nothing(connect):
    own = connect("imap", HOST | {"folders": ["Nowhere", "INBOX"]})
    with pytest.raises(NotFound, match='"Nowhere"'):
        own.check()
    own.reach()
    (found,) = own.search(about(QUESTION))
    assert own.item(found.reference).attributes["messages"] == 3
    none = connect("imap", HOST | {"folders": ["Nowhere"]})
    for attempt in (
        none.reach,
        lambda: none.search(about(QUESTION)),
        lambda: none.item(found.reference),
    ):
        with pytest.raises(NotFound, match="none of the mail folders"):
            attempt()


# --- times and sizes ----------------------------------------------------------------


def test_a_mailbox_that_was_moved_keeps_the_times_of_its_mails(connect):
    head = "Message-ID: <a@x>\r\nDate: Fri, 31 Jan 2025 10:00:00 +0100\r\nSubject: Old\r\n\r\nx"
    for arrived, at in (
        ("05-Mar-2026 08:00:00 +0000", "2025-01-31T09:00"),
        # A sender can say any time, but not one after the mail had arrived.
        (" 1-Jan-2025 08:00:00 +0000", "2025-01-01T08:00"),
        ("nonsense", "2025-01-31T09:00"),
    ):
        fetched = f'* 1 FETCH (UID 1 INTERNALDATE "{arrived}" BODY[]<0> {{{len(head)}}}\r\n{head})'
        server = answering(SEARCH="* SEARCH 1\r\nTAG OK done", FETCH=f"{fetched}\r\nTAG OK done")
        found = connect("imap", HOST, connect=server).item("mail item/a@x")
        assert found.at.isoformat().startswith(at), arrived


def test_a_large_mail_is_read_in_part_and_says_so(own, sim, monkeypatch):
    write(sim, "large", "The first line. " + "Many words about parcels. " * 400)
    write(sim, "files", "The plan is attached.", attachments=["plan.pdf", "map.pdf"])
    monkeypatch.setattr(imap, "MAX_MAIL", 3_000)
    text = own.item("mail item/large-0@mail.example").text
    assert "The first line." in text
    assert "[the rest of this message was not read]" in text
    monkeypatch.setattr(imap, "MAX_MAIL", 900)
    text = own.item("mail item/files-0@mail.example").text
    assert "The plan is attached." in text and text.endswith("maybe more")


def test_an_answer_that_is_too_large_is_not_read(connect):
    server = answering(SEARCH="* SEARCH 1\r\nTAG OK done", FETCH="* 1 FETCH (BODY[] {99000000}")
    with pytest.raises(Unavailable):
        connect("imap", HOST, connect=server).item("mail item/a@x")


# --- words ------------------------------------------------------------------------


def test_a_server_without_unicode_still_finds_the_plain_form(own, sim, monkeypatch):
    write(sim, "torles", "A torles es a törlés.")
    search = Mailserver.search

    def old(self, asked):
        if asked.startswith("CHARSET"):
            raise Stop(404)
        return search(self, asked)

    monkeypatch.setattr(Mailserver, "search", old)
    assert titles(own.search(about("törlés"))) == ["torles"]


def test_days_have_room_for_every_time_zone(own, sim):
    at = sim.at(10)
    own.search(about(QUESTION, since=at, until=at))
    asked = commands(sim, "search")[0]
    before, after = (f"{at + timedelta(days=n):%d-%b-%Y}" for n in (-1, 2))
    assert f"SENTSINCE {before} SENTBEFORE {after}" in asked


# --- signing in --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "error"),
    [
        ("NO [AUTHENTICATIONFAILED] {secret}", Refused),
        ("NO {secret}", Refused),
        ("NO [AUTHORIZATIONFAILED] {secret}", Denied),
        ("NO [UNAVAILABLE] {secret}", Unavailable),
        ("BAD {secret}", Unavailable),
    ],
)
def test_why_nobody_can_sign_in_is_told_without_what_the_server_said(connect, said, error):
    server = answering(LOGIN=f"TAG {said.format(secret=CANARIES['secret'])}")
    with pytest.raises(error) as caught:
        connect("imap", HOST, connect=server).check()
    assert type(caught.value) is error and CANARIES["secret"] not in str(caught.value)


def test_people_only_sign_in_to_their_own_mailbox(connect):
    connect("imap", HOST).check()
    with pytest.raises(Refused):
        connect("imap", HOST, credential=basic("alice", "wrong")).check()
    with pytest.raises(Denied):
        connect("imap", HOST, user="eve").check()


@pytest.mark.parametrize("password", ["jelszó", "a\r\nb LOGOUT", "a\0b"])
def test_a_password_that_cannot_be_sent_is_explained(connect, sim, password):
    with pytest.raises(Invalid, match="ASCII"):
        connect("imap", HOST, credential=basic("alice", password)).check()
    assert sim.requests == []


def test_quotes_in_a_name_or_password_change_no_command(connect):
    said = []

    def dial(host, port):
        near, far = socket.socketpair()

        def serve():
            with far, far.makefile("rb") as lines:
                far.sendall(b"* OK ready\r\n")
                for line in lines:
                    said.append(line.decode().strip().partition(" ")[2])
                    tag = line.split(b" ")[0]
                    far.sendall(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")

        threading.Thread(target=serve, daemon=True).start()
        return near

    connect("imap", HOST, connect=dial, credential=basic('a"b c', 'p"q\\r')).check()
    assert 'LOGIN "a\\"b c" "p\\"q\\\\r"' in said


def test_only_servers_that_the_installation_allows_are_reached(connect):
    asked = []

    def refuse(address):
        asked.append(address)
        raise Invalid("not allowed here")

    own = connect(
        "imap", HOST, check_origin=refuse, connect=lambda *_: pytest.fail("it was reached")
    )
    with pytest.raises(Invalid, match="not allowed"):
        own.check()
    assert asked == ["https://mail.shop.example:993"]


# --- servers that answer strangely -----------------------------------------------------


@pytest.mark.parametrize(
    "answers",
    [
        {"LOGIN": None},
        {"EXAMINE": None},
        {"SEARCH": None},
        {"SEARCH": "TAG NO {secret}"},
        {"SEARCH": "TAG BAD {secret}"},
        {"SEARCH": "* SEARCH one two\r\nTAG OK done"},
        {"SEARCH": "{secret}"},
        {"SEARCH": "* SEARCH 1\r\nTAG OK done", "FETCH": None},
        {"SEARCH": "* SEARCH 1\r\nTAG OK done", "FETCH": "TAG NO {secret}"},
        {"SEARCH": "* SEARCH 1\r\nTAG OK done", "FETCH": "* 1 FETCH (BODY[] {20}\r\nshort"},
    ],
)
def test_a_broken_answer_is_a_problem_of_the_mail_system(connect, answers, monkeypatch):
    monkeypatch.setattr(imap, "PATIENCE", 0.5)
    answers = {k: v and v.replace("{secret}", CANARIES["secret"]) for k, v in answers.items()}
    own = connect("imap", HOST, connect=answering(**answers))
    for attempt in (lambda: own.search(about("orders")), lambda: own.item("mail item/a@x")):
        with pytest.raises(Unavailable) as error:
            attempt()
        assert CANARIES["secret"] not in str(error.value)


def test_mails_are_understood_in_whatever_order_a_server_tells_about_them():
    head = b"Message-ID: <a@x>\r\n\r\n"
    rows = [
        (b"1 (BODY[]<0> {23}", head),
        b' UID 7 INTERNALDATE "05-Mar-2026 08:00:00 +0000" RFC822.SIZE 23)',
        # Somebody read another mail at the same time.
        b"9 (FLAGS (\\Seen))",
        b"9 (UID 12 FLAGS (\\Seen))",
        (b"2 (UID 8 RFC822.SIZE 99 BODY[]<0> {23}", head),
        b")",
        # An empty text is no literal, and a mail without its number cannot be used.
        b'3 (UID 10 BODY[]<0> "")',
        (b"4 (BODY[]<0> {23}", head),
        b")",
        None,
    ]
    found = [*imap._rows(rows)]
    assert [(row.uid, row.size, row.raw) for row in found] == [
        (7, 23, head),
        (8, 99, head),
        (10, 0, b""),
    ]
    assert found[0].arrived.year == 2026 and found[1].arrived is None


def test_mails_that_only_name_a_conversation_do_not_join_it(connect):
    """A server compares parts of an id, and a sender can write any ids into a mail."""
    mails = [
        "Message-ID: <aa@x>\r\nSubject: Longer id\r\n\r\nx",
        "Message-ID: <b@x>\r\nReferences: <other@x> <a@x>\r\nSubject: Elsewhere\r\n\r\nx",
        "Message-ID: <a@x>\r\nSubject: The one\r\n\r\nx",
    ]
    fetched = "".join(
        f"* {n} FETCH (UID {n} BODY[]<0> {{{len(mail)}}}\r\n{mail})\r\n"
        for n, mail in enumerate(mails, 1)
    )
    server = answering(SEARCH="* SEARCH 1 2 3\r\nTAG OK done", FETCH=f"{fetched}TAG OK done")
    found = connect("imap", HOST, connect=server).item("mail item/a@x")
    assert found.title == "The one" and found.attributes["messages"] == 1


def test_a_server_that_answers_like_this_is_fine_otherwise(connect):
    server = answering(SEARCH="* SEARCH\r\nTAG OK done")
    own = connect("imap", HOST, connect=server)
    own.check()
    assert own.search(about("orders")) == []
    with pytest.raises(NotFound):
        own.item("mail item/a@x")


@pytest.mark.parametrize("key", ['a" OR ALL "', "a b", "é@x", "a\\", "<a@x>", "a\r\nb", ""])
def test_a_reference_cannot_change_what_is_asked(own, sim, key):
    with pytest.raises(NotFound):
        own.item(f"mail item/{key}")
    assert not re.search("login|search", repr([r.path for r in sim.requests]))

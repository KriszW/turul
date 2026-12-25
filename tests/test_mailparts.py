"""Mails as they arrive, however their senders encoded or broke them."""

import random
from datetime import UTC, datetime
from email.message import EmailMessage

import pytest

from turul.providers.mailparts import CUT, MAX_FILES, UNREADABLE, message, parse

HEAD = "From: Priya <praman@shop.example>\r\nSubject: Orders\r\n"


def read(raw, **more):
    return message(parse(raw if isinstance(raw, bytes) else raw.encode()), **more)


def body(kind, content, encoding="8bit"):
    head = f"{HEAD}Content-Type: {kind}\r\nContent-Transfer-Encoding: {encoding}\r\n\r\n"
    return read(head.encode() + content).body


def several(way, *parts):
    text = "".join(f"--b\r\n{part}\r\n" for part in parts)
    return f'{HEAD}Content-Type: multipart/{way}; boundary="b"\r\n\r\n{text}--b--\r\n'


PLAIN = "Content-Type: text/plain\r\n\r\nPlain words."
HTML = "Content-Type: text/html\r\n\r\n<p>Shown <b>words</b>.</p>"
LOGO = "Content-Type: image/png; name=logo.png\r\nContent-ID: <logo>\r\n\r\nx"


@pytest.mark.parametrize(
    ("kind", "content", "text"),
    [
        ("text/plain; charset=iso-8859-2", "őszi törlés".encode("iso-8859-2"), "őszi törlés"),
        ("text/plain; charset=iso-2022-jp", "注文".encode("iso-2022-jp"), "注文"),
        # Many programs name another encoding than the one they use.
        ("text/plain; charset=iso-8859-1", "törlés".encode(), "törlés"),
        ("text/plain", "törlés".encode(), "törlés"),
        ("text/plain; charset=x-unknown", "t\xf6rl".encode("latin-1"), "t\ufffdrl"),
        # Python has encodings that are not for mail.
        ("text/plain; charset=punycode", b"trls-6qa3b", "trls-6qa3b"),
        ("text/plain; charset=rot13", b"beqre", "beqre"),
        ("application/pdf", b"%PDF-", ""),
    ],
)
def test_text_is_read_in_the_encoding_it_has(kind, content, text):
    assert body(kind, content) == text


def test_transfer_encodings_are_undone_even_when_they_are_broken():
    assert body("text/plain; charset=utf-8", b"t=C3=B6rl=\r\n=C3=A9s", "quoted-printable") == (
        "törlés"
    )
    assert body("text/plain", b"b3JkZXJz", "base64") == "orders"
    # What was cut off is missing, and the rest is still text.
    assert body("text/plain", b"b3Jk\r\nZXJzI", "base64") == "orders"
    assert body("text/plain", b"=ZZ order", "quoted-printable") == "=ZZ order"


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (several("alternative", PLAIN, HTML), "Shown words."),
        # What mail programs show is the last version that has something to read.
        (
            several("alternative", PLAIN, "Content-Type: text/html\r\n\r\n<img src=a>"),
            "Plain words.",
        ),
        (
            several("alternative", PLAIN, "Content-Type: text/calendar\r\n\r\nBEGIN:VCALENDAR"),
            "Plain words.",
        ),
        (several("mixed", PLAIN, HTML), "Plain words.\n\nShown words."),
        (several("mixed", PLAIN, LOGO), "Plain words."),
        (several("mixed"), UNREADABLE),
        (f"{HEAD}Content-Type: multipart/mixed\r\n\r\nNo parts.", UNREADABLE),
    ],
)
def test_the_version_that_people_see_is_read(raw, text):
    assert read(raw).body == text


def test_files_are_named_and_not_read():
    notes = "Content-Type: text/plain; name=notes.txt\r\n\r\nInside of a file."
    coded = (
        "Content-Type: application/pdf\r\n"
        "Content-Disposition: attachment; filename*=utf-8''sz%C3%A1mla.pdf\r\n\r\nx"
    )
    nameless = "Content-Type: application/zip\r\nContent-Disposition: attachment\r\n\r\nx"
    forwarded = (
        "Content-Type: message/rfc822\r\n\r\n"
        "Subject: =?utf-8?q?R=C3=A9gi?=\r\nFrom: a@shop.example\r\n\r\nOf another mail."
    )
    raw = several("mixed", PLAIN, notes, coded, LOGO, nameless, forwarded)
    found = read(raw, attached=True)
    assert found.attachments == ("notes.txt", "számla.pdf", "without a name", "Régi")
    assert found.body == "Plain words."
    assert read(raw).attachments == ()
    assert len(read(several("mixed", *[notes] * 80), attached=True).attachments) == MAX_FILES


@pytest.mark.parametrize(
    ("sender", "address"),
    [
        ("=?utf-8?q?T=C3=B3th=2C_Kl=C3=A1ra?= <k@shop.example>", ("Tóth, Klára", "k@shop.example")),
        ('"Tóth, Klára" <k@shop.example>', ("Tóth, Klára", "k@shop.example")),
        # One letter was cut in two.
        ("=?utf-8?q?Kl=C3?= =?utf-8?q?=A1ra?= <k@shop.example>", ("Klára", "k@shop.example")),
        ("=?x-odd?q?Kl=C3=A1ra?= <k@shop.example>", ("Klára", "k@shop.example")),
        ("=?utf-8?q?A=0D=0ABcc=3A_x?= <k@shop.example>", ("A Bcc: x", "k@shop.example")),
        ("=?utf-8?b?a?= <k@shop.example>", ("=?utf-8?b?a?=", "k@shop.example")),
        ("k@shop.example", ("", "k@shop.example")),
        ("Klára Tóth <<k@shop.example>", ("", "k@shop.example")),
        ("Nobody", ("", "")),
        ("", ("", "")),
    ],
)
def test_senders_are_read_from_any_header(sender, address):
    assert read(f"From: {sender}\r\n\r\nHello").sender == address


def test_receivers_come_from_every_header_that_names_them():
    raw = "To: a@x.example, B <b@x.example>\r\nTo: c@x.example\r\nCC: d@x.example\r\n\r\n"
    assert read(raw).to == tuple(
        (name, f"{who}@x.example") for name, who in (("", "a"), ("B", "b"), ("", "c"), ("", "d"))
    )
    assert read("To: undisclosed-recipients:;\r\n\r\n").to == ()


@pytest.mark.parametrize(
    ("date", "at"),
    [
        ("Tue, 03 Jun 2025 12:00:00 +0200", datetime(2025, 6, 3, 10, tzinfo=UTC)),
        ("Tue, 03 Jun 2025 10:00:00 -0000", datetime(2025, 6, 3, 10, tzinfo=UTC)),
        ("Fri, 31 Dec 9999 23:00:00 -1400", None),
        ("yesterday", None),
        ("", None),
    ],
)
def test_a_date_is_a_time_or_nothing(date, at):
    assert read(f"Date: {date}\r\n\r\n").at == at


def test_when_a_mail_arrived_counts_more_than_what_its_sender_wrote():
    at = datetime(2025, 6, 3, tzinfo=UTC)
    assert read("Date: Tue, 03 Jun 2036 12:00:00 +0200\r\n\r\n", at=at).at == at


def test_parts_without_an_end_do_not_stop_the_reader():
    deep = "".join(
        f"Content-Type: multipart/mixed; boundary=b{n}\r\n\r\n--b{n}\r\n" for n in range(3000)
    )
    found = read(HEAD + deep)
    assert (found.subject, found.body) == ("Orders", UNREADABLE)


def test_damaged_mails_never_raise():
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = "Klára <k@x.example>", "a@x.example", "Törlés"
    mail["Date"] = datetime(2025, 6, 3, tzinfo=UTC)
    mail.set_content("Törlés, plain.")
    mail.add_alternative("<p>Törlés</p>", subtype="html")
    mail.add_attachment(b"%PDF-", maintype="application", subtype="pdf", filename="számla.pdf")
    whole = bytes(mail)
    assert read(whole, attached=True).attachments == ("számla.pdf",)
    chance = random.Random(7)  # noqa: S311
    for _ in range(1500):
        raw = bytearray(whole)
        for _ in range(chance.randint(1, 12)):
            at = chance.randrange(len(raw))
            raw[at : at + chance.randint(0, 4)] = chance.choice(
                (b"", b"\r\n", b"=?", b"\xff", b'"', b";", b"*0*=", b"--", b"\0", b"%", b"<", b":")
            )
        found = read(bytes(raw[: chance.randrange(1, len(raw))]), attached=True)
        assert "\0" not in found.subject + found.body + found.sender[0]


def test_a_mail_that_was_not_read_to_its_end_says_so():
    whole = several("mixed", PLAIN, "Content-Type: application/pdf; name=a.pdf\r\n\r\nabcdef")
    inside = whole[: whole.index("words.")]
    assert read(inside, cut=True).body == f"Plain\n{CUT}"
    found = read(whole[:-12], cut=True, attached=True)
    assert found.body == "Plain words." and found.attachments == ("a.pdf", "maybe more")
    assert read(whole[:-12], cut=True).attachments == ()

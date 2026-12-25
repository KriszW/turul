"""Company mail on any other server, over IMAP and always encrypted.

IMAP knows no conversations, so they are put together from the ids that every answer carries.
Mailboxes are only examined, which also means that no mail becomes a read one.
"""

from __future__ import annotations

import base64
import imaplib
import re
import ssl
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from email import message as mime
from itertools import batched
from typing import Annotated

from pydantic import Field

from ..contracts import BasicCredential, Fact
from ..errors import Denied, Invalid, NotFound, Refused, Unavailable
from .mail import DAY, LISTED, MAX_PAGE, MESSAGES, Hits, Mailbox, Read
from .mailparts import header, ids, message, parse
from .mailtext import Message, in_order
from .sdk import Options, Search, register

# How much of one mail is read, how many are fetched at once, and how long an answer may take.
# Searching a large mailbox without an index is slow.
MAX_MAIL = 200_000
FETCHED = 100
PATIENCE = 60

LIVE = ("UNDELETED", "UNDRAFT")
_KEY = re.compile(r"[!#-;=?-\[\]-~]{1,300}")
_CODE = re.compile(r"\[([A-Z]+)")
_STARTS = re.compile(rb"\d+ \(")


class ImapOptions(Options):
    host: str = Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
    port: int = Field(993, ge=1, le=65535)
    # Conversations are only whole with the folder that has a person's own answers.
    folders: tuple[Annotated[str, Field(pattern=r"^[^\x00-\x1f\x7f]{1,200}$")], ...] = Field(
        ("INBOX",), min_length=1, max_length=20
    )


def quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def folder_name(name: str) -> str:
    """A folder as IMAP writes it, where letters outside of ASCII have an encoding of their own."""

    def shift(letters: re.Match[str]) -> str:
        coded = base64.b64encode(letters[0].encode("utf-16-be")).decode()
        return f"&{coded.rstrip('=').replace('/', ',')}-"

    return quoted(re.sub(r"[^\x20-\x7e]+", shift, name.replace("&", "&-")))


class _Connection(imaplib.IMAP4):
    """IMAP over a connection that the host has opened, through its proxy if it has one."""

    def __init__(self, sock: ssl.SSLSocket):
        self._opened = sock
        super().__init__()

    def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
        return self._opened

    def read(self, size: int) -> bytes:
        if size > MAX_PAGE:
            raise self.abort("an answer is too large")
        return super().read(size)


@dataclass(frozen=True)
class _Row:
    """One mail in an answer."""

    uid: int
    arrived: datetime | None
    size: int
    raw: bytes


def _rows(data: Iterable[object]) -> Iterator[_Row]:
    """Servers may say things in any order, before or after a text, and about other mails too."""
    found: list[tuple[bytes, bytes | None]] = []
    for part in data:
        about, raw = part if isinstance(part, tuple) else (part, None)
        if not isinstance(about, bytes):
            continue
        if _STARTS.match(about):
            found.append((about, raw))
        elif found:
            before, text = found[-1]
            found[-1] = (before + b" " + about, raw if text is None else text)
    for about, raw in found:
        told = about.decode("ascii", "replace")
        uid = re.search(r"\bUID (\d+)", told)
        size = re.search(r"\bRFC822\.SIZE (\d+)", told)
        date = re.search(r'\bINTERNALDATE "\s?([^"]+)"', told)
        if not uid or "BODY[" not in told:
            continue
        try:
            arrived = datetime.strptime(date[1], "%d-%b-%Y %H:%M:%S %z") if date else None
        except ValueError:
            arrived = None
        yield _Row(int(uid[1]), arrived, int(size[1]) if size else 0, raw or b"")


def _root(mail: mime.Message) -> str:
    """The first mail of the conversation that a mail belongs to."""
    for name in ("references", "in-reply-to", "message-id"):
        for key in ids(header(mail, name))[:1]:
            return key
    return ""


def _sent(row: _Row, mail: mime.Message, attached: bool = False) -> Message:
    found = message(mail, attached=attached, cut=row.size > len(row.raw) >= MAX_MAIL)
    # Nothing is sent after it arrived. A mailbox that was moved can say a time that is too late.
    return replace(found, at=min(filter(None, (found.at, row.arrived)), default=None))


class _Session:
    """A mailbox during one operation. What was already asked is not asked again."""

    def __init__(self, imap: _Connection):
        self._imap = imap
        self._folder: str | None = None
        self._words: dict[tuple[str | None, str], set[int]] = {}
        self._heads: dict[tuple[str | None, int], tuple[str, float]] = {}

    def open(self, folder: str) -> bool:
        if folder != self._folder:
            self._folder = None
            answer, _ = self._imap.select(folder_name(folder), readonly=True)
            if answer != "OK":
                return False
            self._folder = folder
        return True

    def each(self, folders: Iterable[str]) -> Iterator[str]:
        """Go through folders. People share the list, but not everybody has all of them."""
        found = False
        for folder in folders:
            if self.open(folder):
                found = True
                yield folder
        if not found:
            raise NotFound("none of the mail folders exists for this account")

    def find(self, *keys: str, literal: bytes | None = None) -> set[int]:
        self._imap.literal = literal
        answer, data = self._imap.uid("SEARCH", *keys)
        if answer != "OK":
            # An old server may know no letters outside of ASCII, but the other forms of a word.
            if literal is not None:
                return set()
            raise Unavailable("a mail server refused a search")
        try:
            return {int(uid) for part in data if part for uid in part.split()}
        except ValueError:
            raise Unavailable("a mail server gave an answer that makes no sense") from None

    def having(self, form: str, times: Sequence[str]) -> set[int]:
        place = (self._folder, form)
        if place not in self._words:
            if form.isascii():
                word = quoted(form)
                keys = ("OR", "OR", "SUBJECT", word, "FROM", word, "BODY", word)
                self._words[place] = self.find(*LIVE, *times, *keys)
            else:
                # Only one value can be sent like this, so it is looked for everywhere.
                keys = ("CHARSET", "UTF-8", *LIVE, *times, "TEXT")
                self._words[place] = self.find(*keys, literal=form.encode())
        return self._words[place]

    def fetch(self, uids: Iterable[int], what: str) -> Iterator[_Row]:
        for some in batched(sorted(uids), FETCHED):
            answer, data = self._imap.uid(
                "FETCH", ",".join(map(str, some)), f"(UID INTERNALDATE {what})"
            )
            if answer != "OK":
                raise Unavailable("a mail server refused to show a mail")
            yield from _rows(data)

    def heads(self, uids: set[int]) -> dict[int, tuple[str, float]]:
        """The conversation of each mail, and when it was sent."""
        fields = "BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO DATE)]"
        for row in self.fetch({u for u in uids if (self._folder, u) not in self._heads}, fields):
            mail = parse(row.raw)
            at = _sent(row, mail).at
            self._heads[self._folder, row.uid] = (_root(mail), at.timestamp() if at else 0.0)
        places = {uid: self._heads.get((self._folder, uid)) for uid in uids}
        return {uid: found for uid, found in places.items() if found and found[0]}

    def mails(self, uids: Iterable[int]) -> Iterator[_Row]:
        yield from self.fetch(uids, f"RFC822.SIZE BODY.PEEK[]<0.{MAX_MAIL}>")

    def end(self) -> None:
        self._imap.logout()


@register
class Imap(Mailbox):
    """One account of a mail server, with a user name and a password that only open that account."""

    kind = "imap"
    accepts = ("basic",)
    options_model = ImapOptions

    def __init__(self, name, options, env):  # type: ignore[no-untyped-def]
        super().__init__(name, options, env)
        self._mine = threading.local()

    @classmethod
    def endpoints(cls, options: ImapOptions) -> Iterable[str]:
        return (f"https://{options.host}:{options.port}",)

    def check(self) -> None:
        with self._session() as box:
            for folder in self.options.folders:
                if not box.open(folder):
                    raise NotFound(f'the mail folder "{folder}" does not exist for this account')

    def reach(self) -> None:
        with self._session() as box:
            if not any(box.open(folder) for folder in self.options.folders):
                raise NotFound("none of the mail folders exists for this account")

    def search(self, query: Search) -> list[Fact]:
        with self._session():
            return super().search(query)

    @contextmanager
    def _session(self) -> Iterator[_Session]:
        """One connection for everything that this thread does until the outer block ends."""
        if session := getattr(self._mine, "session", None):
            yield session
            return
        try:
            imap = self._sign_in()
            self._mine.session = session = _Session(imap)
            try:
                yield session
            except BaseException:
                # Another command could wait for an answer that never comes.
                imap.shutdown()
                raise
            else:
                session.end()
            finally:
                self._mine.session = None
        except (imaplib.IMAP4.error, OSError):
            # What a server says can contain addresses and parts of mails.
            raise Unavailable("a mail server could not be reached") from None

    def _sign_in(self) -> _Connection:
        assert isinstance(self.env.credential, BasicCredential)
        user = self.env.credential.username
        password = self.env.credential.password.get_secret_value()
        if not (user + password).isascii() or not (user + password).isprintable():
            raise Invalid("IMAP allows only letters, digits and signs of ASCII in a password")
        for address in self.endpoints(self.options):
            self.env.check_origin(address)
        sock = self.env.connect(self.options.host, self.options.port)
        try:
            sock.settimeout(PATIENCE)
            imap = _Connection(sock)
            try:
                # Older versions of Python quote the password, but not the user name.
                imap.login(quoted(user), password)
            except imap.abort:
                raise
            except imap.error as error:
                raise _refusal(str(error)) from None
        except BaseException:
            sock.close()
            raise
        return imap

    def _hits(self, searches: Sequence[Sequence[str]], query: Search) -> list[Hits]:
        # Days are compared without a time zone.
        times = ["SENTSINCE", f"{query.since - DAY:%d-%b-%Y}"] if query.since else []
        times += ["SENTBEFORE", f"{query.until + 2 * DAY:%d-%b-%Y}"] if query.until else []
        hits: list[Hits] = [{} for _ in searches]
        with self._session() as box:
            for _ in box.each(self.options.folders):
                having = {
                    word: set[int]().union(*(box.having(form, times) for form in query.forms(word)))
                    for words in searches
                    for word in words
                }
                newest = [
                    sorted(set.intersection(*(having[word] for word in words)))[-LISTED:]
                    for words in searches
                ]
                heads = box.heads({uid for uids in newest for uid in uids})
                for found, uids in zip(hits, newest, strict=True):
                    for key, at in (heads[uid] for uid in uids if uid in heads):
                        found[key] = max(at, found.get(key, 0.0))
        return hits

    def _read(self, keys: Sequence[str], files: bool = False) -> list[Read]:
        found: dict[str, dict[str, Message]] = {key: {} for key in keys}
        more = dict.fromkeys(keys, False)
        good = [key for key in keys if _KEY.fullmatch(key)]
        if good:
            with self._session() as box:
                for folder in box.each(self.options.folders):
                    for key in good:
                        id_ = quoted(key)
                        uids = box.find(
                            *(*LIVE, "OR", "OR", "HEADER", "Message-ID", id_),
                            *("HEADER", "References", id_, "HEADER", "In-Reply-To", id_),
                        )
                        more[key] |= len(uids) > MESSAGES
                        for row in box.mails(sorted(uids)[-MESSAGES:]):
                            mail = parse(row.raw)
                            if _root(mail) != key:
                                continue
                            # The same mail can be in several folders.
                            own = ids(header(mail, "message-id")) or [f"{folder}/{row.uid}"]
                            found[key].setdefault(own[0], _sent(row, mail, files))
        return [
            (in_order(found[key].values())[-MESSAGES:], more[key] or len(found[key]) > MESSAGES)
            for key in keys
        ]


def _refusal(said: str) -> Exception:
    if said.startswith(("LOGIN command error", "command: ")):
        # These are the words of Python for an answer that is neither a yes nor a no.
        return Unavailable("a mail server did not understand the sign-in")
    code = _CODE.search(said)
    match code[1] if code else "":
        case "UNAVAILABLE" | "SERVERBUG" | "INUSE" | "LIMIT":
            return Unavailable("a mail server cannot sign anybody in at the moment")
        case "AUTHORIZATIONFAILED" | "CONTACTADMIN":
            return Denied("the linked account cannot use this mail server", "upstream_denied")
        case _:
            return Refused()

"""A mail server that speaks IMAP. It understands only what Turul sends, and refuses the rest."""

from __future__ import annotations

import base64
import re
import socket
import ssl
import threading
from collections.abc import Callable
from datetime import datetime
from socketserver import BaseRequestHandler, ThreadingTCPServer
from urllib.parse import urlencode

from .core import Request, Simulator, Stop
from .mail import Letter, _named, letters, trail, written

FOLDERS = {"inbox": "INBOX", "junkemail": "Junk", "deleteditems": "Trash", "drafts": "Drafts"}

_VALUE = r'"((?:[^"\\]|\\.)*)"'
_DAY = r"(\d\d-[A-Z][a-z]{2}-\d{4})"
_LIVE = "UNDELETED UNDRAFT"
_TIMES = rf"(?: SENTSINCE {_DAY})?(?: SENTBEFORE {_DAY})?"
LOGIN = re.compile(rf"LOGIN {_VALUE} {_VALUE}")
EXAMINE = re.compile(rf"EXAMINE {_VALUE}")
WORD = re.compile(rf'{_LIVE}{_TIMES} OR OR SUBJECT "(\w+)" FROM "\3" BODY "\3"', re.ASCII)
WORD_UTF8 = re.compile(rf"CHARSET UTF-8 {_LIVE}{_TIMES} TEXT \{{\d+\}}(.+)")
THREAD = re.compile(
    rf'{_LIVE} OR OR HEADER Message-ID "([^"\\]+)" HEADER References "\1" HEADER In-Reply-To "\1"'
)
HEADS = "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO DATE)])"
WHOLE = re.compile(r"\(UID INTERNALDATE RFC822\.SIZE BODY\.PEEK\[\]<0\.(\d+)>\)")


def _plain(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


class _Wrong(Exception):
    """Something this server does not understand."""


class Mailserver:
    """One connection."""

    def __init__(self, sim: Simulator, sock: socket.socket):
        self.sim = sim
        self.sock = sock
        self.file = sock.makefile("rb")
        self.user = ""
        self.folder: list[Letter] | None = None

    def say(self, *lines: str | bytes) -> None:
        parts = [line if isinstance(line, bytes) else line.encode() for line in lines]
        self.sock.sendall(b"".join(part + b"\r\n" for part in parts))

    def serve(self) -> None:
        try:
            self.say("* OK [CAPABILITY IMAP4rev1] ready")
            while line := self.file.readline():
                tag, _, command = line.decode().rstrip("\r\n").partition(" ")
                if literal := re.search(r"\{(\d+)\}$", command):
                    self.say("+ go on")
                    command += self.file.read(int(literal[1])).decode()
                    self.file.readline()
                if not self.answer(tag, command):
                    break
        except OSError:
            pass
        finally:
            self.file.close()
            self.sock.close()

    def answer(self, tag: str, command: str) -> bool:
        verb = command.removeprefix("UID ").partition(" ")[0]
        if verb == "LOGOUT":
            self.say("* BYE", f"{tag} OK bye")
            return False
        try:
            with self.sim.lock:
                self.note(verb, command)
                lines = self.obey(verb, command)
        except _Wrong:
            self.say(f"{tag} BAD simulated upstream detail that must stay private")
        except Stop as stop:
            if stop.status not in (401, 403, 404):
                self.say("* BYE simulated outage")
                return False
            code = {401: "[AUTHENTICATIONFAILED] ", 403: "[AUTHORIZATIONFAILED] "}
            private = "simulated upstream detail that must stay private"
            self.say(f"{tag} NO {code.get(stop.status, '')}{private}")
        else:
            self.say(*lines, f"{tag} OK done")
        return True

    def note(self, verb: str, command: str) -> None:
        """Keep it like the requests of all other systems, but without a password."""
        shown = verb if verb == "LOGIN" else command
        url = f"{self.sim.base_url}/imap/{verb.lower()}?{urlencode({'q': shown})}"
        request = Request("IMAP", url, {}, user=self.user)
        self.sim.requests.append(request)
        if failure := self.sim._failure(request):
            raise Stop(failure.status)

    def obey(self, verb: str, command: str) -> list[str | bytes]:
        if verb == "CAPABILITY":
            return ["* CAPABILITY IMAP4rev1"]
        if verb == "LOGIN" and (said := LOGIN.fullmatch(command)):
            pair = base64.b64encode(f"{_plain(said[1])}:{_plain(said[2])}".encode()).decode()
            request = Request("IMAP", "", {"authorization": f"Basic {pair}"})
            self.user = self.sim._user(request, "imap")
            return []
        if not self.user:
            raise _Wrong
        if verb == "EXAMINE" and (asked := EXAMINE.fullmatch(command)):
            return self.examine(_plain(asked[1]))
        if self.folder is not None and verb == "SEARCH":
            uids = self.search(command.removeprefix("UID SEARCH "))
            return ["* SEARCH" + "".join(f" {uid}" for uid in uids)]
        if self.folder is not None and verb == "FETCH":
            uids, _, what = command.removeprefix("UID FETCH ").partition(" ")
            if re.fullmatch(r"\d+(?:,\d+)*", uids):
                return self.fetch({int(uid) for uid in uids.split(",")}, what)
        raise _Wrong

    def examine(self, name: str) -> list[str | bytes]:
        mine = letters(self.sim, self.user, "imap")
        known = {FOLDERS.get(letter.folder, letter.folder) for letter in mine} | {"INBOX"}
        if name not in known:
            self.folder = None
            raise Stop(404)
        self.folder = [
            letter for letter in mine if FOLDERS.get(letter.folder, letter.folder) == name
        ]
        return [f"* {len(self.folder)} EXISTS", "* OK [UIDVALIDITY 1]", "* OK [READ-ONLY]"]

    def search(self, asked: str) -> list[int]:
        """It compares letters, so a word is also found inside of another one."""
        assert self.folder is not None
        if thread := THREAD.fullmatch(asked):
            return [
                uid
                for uid, letter in enumerate(self.folder, 1)
                if any(thread[1] in key for key in trail(letter))
            ]
        found = WORD.fullmatch(asked) or WORD_UTF8.fullmatch(asked)
        if not found:
            raise _Wrong
        since, until, word = found.groups()
        return [
            uid
            for uid, letter in enumerate(self.folder, 1)
            if (not since or letter.at.date() >= _day(since))
            and (not until or letter.at.date() < _day(until))
            and word.casefold()
            in f"{letter.subject}\n{_named(letter.who)}\n{letter.text}".casefold()
        ]

    def fetch(self, uids: set[int], what: str) -> list[str | bytes]:
        assert self.folder is not None
        whole = WHOLE.fullmatch(what)
        if not whole and what != HEADS:
            raise _Wrong
        lines: list[str | bytes] = []
        for uid, letter in enumerate(self.folder, 1):
            if uid not in uids:
                continue
            mail = written(letter)
            raw = mail.as_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            about, name, text = "", "BODY[]<0>", raw
            if whole:
                about, text = f" RFC822.SIZE {len(raw)}", raw[: int(whole[1])]
            else:
                name = "BODY[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO DATE)]"
                keep = ("Message-ID", "References", "In-Reply-To", "Date")
                heads = "".join(f"{key}: {mail[key]}\r\n" for key in keep if key in mail)
                text = f"{heads}\r\n".encode()
            when = f'INTERNALDATE "{letter.at:%d-%b-%Y %H:%M:%S %z}"'
            # The order is free, and other programs change mails at the same time.
            lines += [
                f"* {uid} FETCH ({when}{about} {name} {{{len(text)}}}".encode()
                + b"\r\n"
                + text
                + f" UID {uid})".encode(),
                f"* {uid} FETCH (FLAGS (\\Seen))",
            ]
        return lines


def _day(value: str) -> object:
    return datetime.strptime(value, "%d-%b-%Y").date()


def dial(sim: Simulator) -> Callable[[str, int], socket.socket]:
    """How to reach the server without a network."""

    def connect(host: str, port: int) -> socket.socket:
        near, far = socket.socketpair()
        threading.Thread(target=Mailserver(sim, far).serve, daemon=True).start()
        return near

    return connect


def listen(sim: Simulator, host: str, port: int, trust: ssl.SSLContext) -> ThreadingTCPServer:
    """A server with TLS from the first byte. The caller has to run it."""

    class Handler(BaseRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(60)
            try:
                sock = trust.wrap_socket(self.request, server_side=True)
            except OSError:
                # Somebody who does not trust the certificate, or who does not speak TLS.
                return
            Mailserver(sim, sock).serve()

    class Server(ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server((host, port), Handler)

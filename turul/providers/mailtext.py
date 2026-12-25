"""Mail as text: what people wrote to each other, without markup and repeated quotes.

Every answer repeats the messages before it. A quote is left out only when its words were already
shown, because a forwarded mail or an answer between the lines exists nowhere else.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser

from ..contracts import Party
from .sdk import MAX_TEXT, Remark, clip, party

# How much of one message is read, how much of it is shown, and how many receivers are named.
MAX_RAW = 1_000_000
MAX_BODY = 20_000
RECEIVERS = 8
# Quotes deeper than this look the same, because every level makes every line longer.
DEPTH = 9

Address = tuple[str, str]


@dataclass(frozen=True)
class Message:
    """One mail. Addresses are pairs of a name, which may be empty, and an address."""

    sender: Address
    to: tuple[Address, ...]
    at: datetime | None
    subject: str
    body: str
    attachments: tuple[str, ...] = ()
    url: str | None = None


# --- HTML -------------------------------------------------------------------

_LINES = frozenset("address article div dl dt dd footer form header hr section table tr".split())
_PARAGRAPHS = frozenset("blockquote h1 h2 h3 h4 h5 h6 ol p pre ul".split())
_SILENT = frozenset(("script", "style", "title", "template"))
_HIDING = frozenset(("div", "span", "table", "tr", "td", "p"))
_UNSEEN = re.compile(r"(?i)display\s*:\s*none|visibility\s*:\s*hidden")
_SPACE = re.compile(r"[ \t\r\n\f\xa0]+")


class _Page(HTMLParser):
    """What a person sees. Hidden text could tell a model things that nobody else notices."""

    def __init__(self, hide: bool = True) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.hidden: tuple[str, int] | None = None
        self._hide = hide
        self._line: list[str] = []
        self._filled = False
        self._quotes = 0
        self._pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden:
            name, depth = self.hidden
            self.hidden = (name, depth + (tag == name))
            return
        values = dict(attrs)
        unseen = "hidden" in values or _UNSEEN.search(values.get("style") or "")
        if tag in _SILENT or (self._hide and tag in _HIDING and unseen):
            self.hidden = (tag, 1)
        elif tag == "br":
            self._end(always=True)
        elif tag in ("td", "th"):
            if self._filled:
                self._line.append(" | ")
        elif tag == "li":
            self._end()
            self._line.append("- ")
        elif tag in _LINES | _PARAGRAPHS:
            # A paragraph in a list item stays on the line of its mark.
            if self._line != ["- "]:
                self._end(gap=tag in _PARAGRAPHS)
            self._quotes += tag == "blockquote"
            self._pre += tag == "pre"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # '<div/>' opens nothing in a browser either, except that it never ends.
        if tag in ("br", "hr") and not self.hidden:
            self._end(always=tag == "br")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            name, depth = self.hidden
            depth -= tag == name
            self.hidden = (name, depth) if depth else None
        elif tag in _LINES | _PARAGRAPHS or tag == "li":
            self._end(gap=tag in _PARAGRAPHS)
            self._quotes = max(0, self._quotes - (tag == "blockquote"))
            self._pre = max(0, self._pre - (tag == "pre"))

    def handle_data(self, data: str) -> None:
        if self.hidden:
            return
        self._filled = self._filled or not data.isspace()
        if not self._pre:
            self._line.append(_SPACE.sub(" ", data))
            return
        first, *rest = data.split("\n")
        self._line.append(first)
        for line in rest:
            self._end(always=True)
            self._line.append(line)
            self._filled = bool(line.strip())

    def close(self) -> None:
        super().close()
        self._end()

    def _end(self, gap: bool = False, always: bool = False) -> None:
        text = "".join(self._line)
        text = text.rstrip() if self._pre else re.sub(r" {2,}", " ", text).strip().rstrip("| ")
        self._line, self._filled = [], False
        mark = "> " * min(self._quotes, DEPTH)
        if text and text != "-":
            self.lines.append(mark + text)
        elif always:
            self.lines.append(mark.rstrip())
        if gap:
            self.lines.append(mark.rstrip())


def page(html: str) -> str:
    """A message in HTML as text, with quotes marked as in plain mail."""
    for hide in (True, False):
        parser = _Page(hide)
        parser.feed(html[:MAX_RAW])
        parser.close()
        # Something hidden that never ends would swallow the message.
        if not parser.hidden:
            break
    return tidy("\n".join(parser.lines))


def tidy(text: str) -> str:
    """Lines without trailing space, and never two empty ones in a row."""
    lines: list[str] = []
    for line in text[:MAX_RAW].replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.replace("\0", "").rstrip()
        if lines and not line.strip("> ") and not lines[-1].strip("> "):
            continue
        lines.append(line)
    while lines and not lines[-1].strip("> "):
        lines.pop()
    return "\n".join(lines).strip("\n")


# --- quotes -------------------------------------------------------------------

_FROM = re.compile(
    r"(?i)\W{0,2}(?:from|von|de|da|van|från|fra|od|feladó|lähettäjä)\s?:\W{0,2}\s*\S"
)
_HEADER = re.compile(r"\W{0,2}[^\W\d_][^\W\d_ .-]{1,19}\s?:\W{0,2}(?:\s|$)")
_DIVIDER = re.compile(r"\s*(?:[-_=*]{5,}|-{2,}[^\n]{3,60}-{2,}|)\s*")
_WHEN = re.compile(r"@|\b\d{1,2}[:.]\d\d\b|\b(?:19|20)\d\d\b")
_OPENING = re.compile(r"(?i)(?:on|am|le|el|il|op|den|em|på|w dniu|dnia)\b.*\d")
_WORDS = re.compile(r"[^\W\d_]{2,}|\d+")
_RUN = 3


def _runs(text: str) -> set[tuple[str, ...]]:
    """Words with the ones after them, so that known words in another order count as new."""
    words = [word.casefold() for word in _WORDS.findall(text)]
    return {tuple(words[at : at + n]) for n in range(1, _RUN + 1) for at in range(len(words))}


def divide(text: str) -> tuple[list[str], list[str], list[str]]:
    """What a person wrote, how the quote at the end is introduced, and the quote."""
    lines = text.split("\n")
    for at, line in enumerate(lines):
        if _FROM.match(line):
            end = at + 1
            while end < len(lines) and end < at + 9 and _HEADER.match(lines[end]):
                end += 1
            if end - at >= 3:
                start = at
                while start and _DIVIDER.fullmatch(lines[start - 1]):
                    start -= 1
                return lines[:start], lines[at:end], lines[end:]
    start = len(lines)
    while start and (not lines[start - 1].strip() or lines[start - 1].startswith(">")):
        start -= 1
    if not any(line.startswith(">") for line in lines[start:]):
        return lines, [], []
    quote = lines[start:]
    intro: list[str] = []
    for count in (1, 2, 3):
        before = lines[max(0, start - count) : start]
        if before and before[-1].endswith(":") and _WHEN.search(" ".join(before)):
            # A long line was broken, and the first part still belongs to it.
            if start > count and _OPENING.match(lines[start - count - 1]):
                before.insert(0, lines[start - count - 1])
            intro = before
            break
    return lines[: start - len(intro)], intro, quote


def _news(quote: Sequence[str], seen: set[tuple[str, ...]]) -> list[str]:
    """The lines of a quote that were not shown yet, with the lines around them."""
    new = [at for at, line in enumerate(quote) if not _runs(line) <= seen]
    shown = sorted({n for at in new for n in range(at - 2, at + 3) if 0 <= n < len(quote)})
    lines: list[str] = []
    for before, at in zip([-1, *shown], shown, strict=False):
        lines += ["[...]"] if at > before + 1 else []
        lines.append(quote[at])
    return lines + (["[...]"] if shown and shown[-1] < len(quote) - 1 else [])


def _own(lines: Sequence[str]) -> str:
    """Without the signature. It is only recognized by the line that mail programs put there."""
    for at, line in enumerate(lines):
        if line.rstrip() == "--" and len(lines) - at <= 12:
            lines = lines[:at]
            break
    return "\n".join(lines).strip()


# --- people -------------------------------------------------------------------

_VIA = re.compile(r"(?i)\s+(?:via|by way of)\s+.*$")
_ASIDE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
_NAMED = re.compile(
    r"(?<!\w)((?:[^\W\d_a-z][\w.'\u2019-]{0,40},?[ ]){1,4})"
    r"[<\[](?:mailto:)?([^\s<>\[\]@]{1,80}@[^\s<>\[\]]{1,200})[>\]]"
)


def _name(name: str) -> str:
    """A name as people say it: 'Kovács, Dóra (Legal)' is Dóra Kovács."""
    name = _ASIDE.sub("", _VIA.sub("", " ".join(name[:200].split()).strip("'\"")))
    last, comma, first = name.partition(", ")
    if comma and "," not in first and len(name.split()) <= 4:
        name = f"{first} {last}"
    return name


def person(role: str, address: Address) -> list[Party]:
    name, mail = address
    return party(role, _name(name) or mail, name, mail)


def people(messages: Iterable[Message]) -> list[Party]:
    """Everybody in a conversation, so that the tokenizer knows them."""
    found: dict[tuple[str, str], Party] = {}
    for message in messages:
        named = [(name.strip(" ,"), mail) for name, mail in _NAMED.findall(message.body)]
        for role, address in [
            ("sender", message.sender),
            *(("receiver", item) for item in message.to),
            *(("named", item) for item in named),
        ]:
            for who in person(role, address):
                found.setdefault(address, who)
    return list(found.values())


# --- conversations --------------------------------------------------------------

_PREFIX = re.compile(
    r"(?i)\s*(?:(?:re|aw|sv|vs|antw|odp|fwd?|wg|tr|rv|vá|tov|továbbítás)(?:\[\d+\])?\s?:\s*)+"
)


def subject(text: str) -> str:
    """What a conversation is about, without the marks of answers."""
    marks = _PREFIX.match(text)
    return " ".join(text[marks.end() if marks else 0 :].split()) or "(no subject)"


def _receivers(message: Message) -> str:
    names = [who.name for item in message.to for who in person("receiver", item)]
    more = len(names) - RECEIVERS
    names = names[:RECEIVERS] + ([f"{more} more"] if more > 0 else [])
    return f"to {', '.join(names)}" if names else ""


def _remarks(messages: Iterable[Message]) -> list[str]:
    seen: set[tuple[str, ...]] = set()
    found = []
    for message in messages:
        own, intro, quote = divide(message.body)
        if more := _news(quote, seen):
            # A signature is only cut where nothing follows it.
            body = "\n".join(["\n".join(own).strip(), "", *intro, *more]).strip()
        else:
            body = _own(own)
        seen |= _runs(message.body)
        files = ", ".join(message.attachments)
        parts = [clip(body, MAX_BODY) or "[only repeats earlier messages]" if quote or body else ""]
        parts += [f"Attachments: {files}"] if files else []
        text = "\n\n".join(filter(None, parts)) or "[no text]"
        found.append(
            Remark(person("sender", message.sender), message.at, text, _receivers(message)).text()
        )
    return found


def in_order(messages: Iterable[Message]) -> list[Message]:
    start = datetime.min.replace(tzinfo=UTC)
    return sorted(messages, key=lambda message: message.at or start)


def conversation(messages: Sequence[Message], missing: bool = False) -> str:
    """A whole conversation with the oldest message first. The newest ones are never cut off."""
    remarks = _remarks(messages)
    room, first = MAX_TEXT - 100, len(remarks)
    while first and (room := room - len(remarks[first - 1]) - 2) > 0:
        first -= 1
    first = min(first, len(remarks) - 1)
    if first > 0:
        # Quotes of messages that are left out now say something new.
        missing, remarks = True, _remarks(messages[first:])
    note = ["[older messages are not shown]"] if missing else []
    return clip("\n\n".join(note + remarks))

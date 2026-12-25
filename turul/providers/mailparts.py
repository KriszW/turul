"""What a mail is made of: headers, texts and files, however a sender encoded them.

Senders can write anything into a mail, so nothing here may fail because of what it says.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime
from email import message as mime
from email import message_from_bytes
from email.errors import HeaderParseError, InvalidBase64LengthDefect
from email.header import decode_header
from email.utils import getaddresses, parsedate_to_datetime

from .mailtext import Address, Message, page, tidy

MAX_HEADER = 20_000
MAX_FILES = 50
UNREADABLE = "[this message could not be read]"
CUT = "[the rest of this message was not read]"

# Python knows more encodings than mails use, and some of them are slow or not for text.
_CHARSET = re.compile(
    r"(?i)(?:us-?ascii|utf|iso|latin|windows|cp|koi8|mac|gb|hz|big5|euc|ks|shift)"
)
_ADDRESS = re.compile(r"[^\s<>()\[\],;:\"@]{1,80}@[^\s<>()\[\],;:\"@]{1,200}")
_IDS = re.compile(r"<([^\s\"\\<>]{1,300})>")
_CONTROL = re.compile(r"[\0-\x1f\x7f]+")


def decode(data: bytes, charset: str | None = None) -> str:
    """Bytes as text. What is right as UTF-8 is UTF-8, because many mails name another one."""
    if not data.isascii():
        try:
            return data.decode()
        except UnicodeDecodeError:
            pass
    name = charset if charset and _CHARSET.match(charset) else "utf-8"
    try:
        return data.decode(name, "replace")
    except (LookupError, UnicodeError):
        return data.decode("utf-8", "replace")


def header(mail: mime.Message, name: str) -> str:
    """A header as it was sent, with everything after each other if it is there more than once."""
    values = [str(value) for key, value in mail.raw_items() if key.lower() == name]
    # Letters that do not belong into a header are kept by Python as single bytes.
    raw = ", ".join(values)[:MAX_HEADER].encode("utf-8", "surrogateescape")
    return " ".join(decode(raw).split())


def words(value: str) -> str:
    """A header with its encoded words, such as ``=?utf-8?q?K=C3=A1r?=``, as text."""
    try:
        parts = decode_header(value)
    except HeaderParseError:
        return value
    written = "".join(
        part
        if isinstance(part, str)
        else part.decode("raw-unicode-escape", "replace")
        if charset is None
        else decode(part, charset)
        for part, charset in parts
    )
    return _CONTROL.sub(" ", written).strip()


def addresses(value: str) -> tuple[Address, ...]:
    """The people in a header. A name can hold a comma once it is decoded, but not before."""
    found = [(words(name), mail) for name, mail in getaddresses([value]) if "@" in mail]
    return tuple(found) or tuple(("", mail) for mail in _ADDRESS.findall(value))


def ids(value: str) -> list[str]:
    return _IDS.findall(value)


def _sent(value: str) -> datetime | None:
    try:
        found = parsedate_to_datetime(value)
        # It has to be a time that every time zone knows.
        return (found if found.tzinfo else found.replace(tzinfo=UTC)).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _file(part: mime.Message) -> str | None:
    """The name of a part that is a file and not something to read in the message."""
    kind, way = part.get_content_type(), part.get_content_disposition()
    name = " ".join(words(part.get_filename() or "").split())
    if kind == "message/rfc822":
        inside = part.get_payload()
        about = words(header(inside[0], "subject")) if part.is_multipart() else ""
        return name or about or "a forwarded message"
    if way == "attachment" or name:
        return name or "without a name"
    return None


def _shown(part: mime.Message) -> bool:
    """Whether it is only decoration, such as the logo in a signature."""
    return part.get_content_maintype() == "image" and (
        part.get_content_disposition() == "inline" or "content-id" in part
    )


def _leaves(part: mime.Message) -> Iterator[mime.Message]:
    if part.get_content_maintype() == "multipart" and part.is_multipart():
        for inside in part.get_payload():
            yield from _leaves(inside)
    else:
        yield part


def text(part: mime.Message) -> str:
    """What a person reads. Of several versions it is the last one, as in a mail program."""
    if part.get_content_maintype() == "multipart":
        if not part.is_multipart():
            return UNREADABLE
        if part.get_content_subtype() == "alternative":
            return next(filter(None, map(text, reversed(part.get_payload()))), "")
        return "\n\n".join(filter(None, map(text, part.get_payload())))
    kind = part.get_content_type()
    if kind not in ("text/plain", "text/html") or _file(part):
        return ""
    written = decode(_content(part), part.get_content_charset())
    return page(written) if kind == "text/html" else tidy(written)


def _content(part: mime.Message) -> bytes:
    raw = part.get_payload(decode=True)
    if any(isinstance(defect, InvalidBase64LengthDefect) for defect in part.defects):
        # The end is missing, and Python then gives back the letters of base64 themselves.
        with suppress(ValueError):
            raw = base64.b64decode("".join(str(part.get_payload()).split())[:-1], validate=True)
    return raw if isinstance(raw, bytes) else b""


def files(part: mime.Message) -> tuple[str, ...]:
    names = [_file(leaf) for leaf in _leaves(part) if not _shown(leaf)]
    return tuple(name[:200] for name in names if name)[:MAX_FILES]


def parse(raw: bytes) -> mime.Message:
    try:
        return message_from_bytes(raw)
    except RecursionError:
        # Parts in parts in parts. The headers are still good.
        return message_from_bytes(re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0])


def message(
    mail: mime.Message,
    at: datetime | None = None,
    url: str | None = None,
    attached: bool = False,
    cut: bool = False,
) -> Message:
    """A mail with its headers and text.

    ``at`` is when it arrived, if the system knows it. ``cut`` says that only the beginning of
    the mail was read.
    """
    try:
        body, names = text(mail), files(mail) if attached else ()
        if cut and text([*_leaves(mail)][-1]):
            body += f"\n{CUT}"
        elif cut:
            names += ("maybe more",) * attached
    except Exception:
        # Broken mails raise all kinds of errors in 'email', and one of them must not hide others.
        body, names = UNREADABLE, ()
    senders = addresses(header(mail, "from"))
    return Message(
        sender=senders[0] if senders else ("", ""),
        to=addresses(header(mail, "to")) + addresses(header(mail, "cc")),
        at=at or _sent(header(mail, "date")),
        subject=words(header(mail, "subject")),
        body=body,
        attachments=names,
        url=url,
    )

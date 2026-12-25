"""Mailboxes: Microsoft 365 and Gmail."""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
from typing import Any

from .company import Human
from .core import Request, Response, Simulator, Stop, reply, route
from .work import _fits


@dataclass(frozen=True)
class Letter:
    """One mail in one mailbox, as text and as a mail program would write it."""

    id: str
    thread: str
    who: Human
    to: list[Human]
    cc: list[Human]
    at: datetime
    subject: str
    text: str
    html: str
    files: list[str]
    folder: str


def _who(sim: Simulator, name: str) -> Human:
    """Somebody of the company, or an outsider as ``Name <address>``."""
    if name in sim.company["people"]:
        return sim.company["people"][name]
    shown, _, mail = name.rpartition(" <")
    return Human(shown, "", mail.rstrip(">") if shown else name)


def _paragraphs(text: str) -> str:
    parts = [escape(part).replace("\n", "<br>\n") for part in text.strip().split("\n\n")]
    return "".join(f"<p>{part}</p>\n" for part in parts)


def _gmail(own: str, page: str, last: Letter | None) -> tuple[str, str]:
    if last is None:
        return own, f'<div dir="ltr">{page}</div>'
    when = f"{last.at:%a, %d %b %Y at %H:%M}"
    quoted = "\n".join(f"> {line}".rstrip() for line in last.text.split("\n"))
    text = f"{own}\n\nOn {when}, {last.who.name} <{last.who.mail}> wrote:\n\n{quoted}"
    html = (
        f'<div dir="ltr">{page}</div><br><div class="gmail_quote"><div dir="ltr" '
        f'class="gmail_attr">On {when}, {escape(last.who.name)} &lt;<a href="mailto:'
        f'{last.who.mail}">{last.who.mail}</a>&gt; wrote:<br></div>'
        f'<blockquote class="gmail_quote">{last.html}</blockquote></div>'
    )
    return text, html


def _outlook(own: str, page: str, last: Letter | None) -> tuple[str, str]:
    text, html = own, page
    if last is not None:
        head = {
            "From": f"{last.who.name} <{last.who.mail}>",
            "Sent": f"{last.at:%A, %B %d, %Y %I:%M %p}",
            "To": "; ".join(f"{who.name} <{who.mail}>" for who in last.to),
            "Subject": last.subject,
        }
        lines = "\n".join(f"{name}: {value}" for name, value in head.items())
        text = f"{own}\n\n________________________________\n{lines}\n\n{last.text}"
        rows = "<br>\n".join(f"<b>{name}:</b> {escape(value)}" for name, value in head.items())
        html = (
            f'{page}<div style="border-top:solid #E1E1E1 1.0pt"><p class="MsoNormal">{rows}'
            f"</p></div>{last.html}"
        )
    style = "<style><!-- p.MsoNormal {margin:0cm} --></style>"
    return text, f"<html><head>{style}</head><body lang=EN-US>{html}</body></html>"


STYLES = {"gmail": _gmail, "outlook": _outlook}


def letters(sim: Simulator, box: str, system: str = "microsoft-mail") -> list[Letter]:
    """Every mail in a mailbox, the oldest first."""
    found = []
    for name, thread in sim.company["mail"].items():
        if box not in thread["in"] or thread.get("system", "microsoft-mail") != system:
            continue
        last = None
        for number, row in enumerate(thread["messages"]):
            own = row["text"].strip()
            write = STYLES[row.get("style", "gmail")]
            text, html = write(own, row.get("html") or _paragraphs(own), last)
            last = Letter(
                id=f"{name}-{number}",
                thread=name,
                who=_who(sim, row["who"]),
                to=[_who(sim, who) for who in row.get("to", [])],
                cc=[_who(sim, who) for who in row.get("cc", [])],
                at=sim.at(row["ago"]),
                subject=f"{'Re: ' if number else ''}{thread['subject']}",
                text=text,
                html=html,
                files=row.get("attachments", []),
                folder=row.get("folder", thread.get("folder", "inbox")),
            )
            found.append(last)
    return sorted(found, key=lambda letter: letter.at)


def _named(who: Human) -> str:
    return f"{who.name} {who.mail}"


def trail(letter: Letter) -> list[str]:
    """The ids of the conversation until this mail, whose own id is the last one."""
    number = int(letter.id.rpartition("-")[2])
    return [f"<{letter.thread}-{n}@mail.example>" for n in range(number + 1)]


def written(letter: Letter) -> EmailMessage:
    """A mail as it travels between servers."""
    mail = EmailMessage()
    mail["From"] = _address(letter.who)
    mail["To"] = [_address(who) for who in letter.to]
    if letter.cc:
        mail["Cc"] = [_address(who) for who in letter.cc]
    mail["Subject"] = letter.subject
    mail["Date"] = letter.at
    *before, mail["Message-ID"] = trail(letter)
    if before:
        mail["In-Reply-To"] = before[-1]
        mail["References"] = " ".join(before)
    mail.set_content(letter.text)
    mail.add_alternative(letter.html, subtype="html")
    for name in letter.files:
        mail.add_attachment(b"%PDF-", maintype="application", subtype="pdf", filename=name)
    return mail


def _address(who: Human) -> Address:
    return Address(who.name, addr_spec=who.mail)


# --- Microsoft 365 --------------------------------------------------------------

_FORM = r"\w+\*"
_ANY = rf"(?:{_FORM}|\({_FORM}(?: OR {_FORM})+\))"
KQL = re.compile(
    rf'"(?P<words>{_ANY}(?: AND {_ANY})*)'
    r"(?: AND received>=(?P<since>\d{4}-\d\d-\d\d))?"
    r'(?: AND received<=(?P<until>\d{4}-\d\d-\d\d))?"'
)
THREAD = re.compile(
    r"receivedDateTime ge 1970-01-01T00:00:00Z and conversationId eq '([^']+)'"
)  # fmt: skip
_OWNER = r"/graph/v1\.0/(me|users/[^/]+)"


def graph_id(kind: str, value: str) -> str:
    return kind + base64.urlsafe_b64encode(value.encode()).decode()


def _box(sim: Simulator, request: Request, owner: str) -> str:
    if owner == "me":
        return request.user
    box = owner.removeprefix("users/")
    if request.user not in sim.company["mailboxes"].get(box, []):
        raise Stop(403)
    return box


def _party(who: Human) -> dict[str, Any]:
    return {"emailAddress": {"name": who.name, "address": who.mail}}


@route("GET", _OWNER + r"/mailFolders/(inbox|junkemail|deleteditems)", "microsoft-mail")
def graph_folder(sim: Simulator, request: Request, owner: str, folder: str) -> Response:
    box = _box(sim, request, owner)
    if owner != "me" and folder != "inbox":
        # Usually only the inbox of a mailbox is shared.
        raise Stop(404)
    return reply({"id": graph_id("AAMk", f"{box}/{folder}")})


def _graph(box: str, letter: Letter) -> dict[str, Any]:
    return {
        "id": graph_id("AAMk", f"{box}/{letter.id}"),
        "conversationId": graph_id("AAQk", f"{box}/{letter.thread}"),
        "subject": letter.subject,
        "from": _party(letter.who),
        "toRecipients": [_party(who) for who in letter.to],
        "ccRecipients": [_party(who) for who in letter.cc],
        "receivedDateTime": f"{letter.at:%Y-%m-%dT%H:%M:%SZ}",
        "isDraft": letter.folder == "drafts",
        "hasAttachments": bool(letter.files),
        "parentFolderId": graph_id("AAMk", f"{box}/{letter.folder}"),
        "body": {"contentType": "html", "content": letter.html},
        "webLink": f"https://outlook.office365.com/owa/?ItemID={letter.id}",
    }


@route("GET", _OWNER + r"/messages", "microsoft-mail")
def graph_messages(sim: Simulator, request: Request, owner: str) -> Response:
    box = _box(sim, request, owner)
    found = letters(sim, box)[::-1]
    top, skip = int(request.one("$top", "10")), int(request.one("$skip", "0"))
    if not 1 <= top <= 1000:
        raise Stop(400)
    if search := request.one("$search"):
        asked = KQL.fullmatch(search)
        if not asked or {"$filter", "$orderby", "$skip"} & {*request.query}:
            raise Stop(400)
        since, until = asked["since"] or "", asked["until"] or "9999"
        found = [
            letter
            for letter in found
            if since <= f"{letter.at:%Y-%m-%d}" <= until
            and _fits(asked["words"], [letter.subject, _named(letter.who), letter.text])
        ]
    else:
        wanted = THREAD.fullmatch(request.one("$filter"))
        if not wanted or request.one("$orderby") != "receivedDateTime desc":
            raise Stop(400)
        found = [
            letter for letter in found if graph_id("AAQk", f"{box}/{letter.thread}") == wanted[1]
        ]
    fields = request.one("$select").split(",")
    rows = [_graph(box, letter) for letter in found[skip : skip + top]]
    answer: dict[str, Any] = {"value": [{name: row[name] for name in fields} for row in rows]}
    if len(found) > skip + top:
        answer["@odata.nextLink"] = f"{sim.base_url}/graph/v1.0/next"
    return reply(answer)


@route("GET", _OWNER + r"/messages/([^/]+)/attachments", "microsoft-mail")
def graph_files(sim: Simulator, request: Request, owner: str, message: str) -> Response:
    box = _box(sim, request, owner)
    for letter in letters(sim, box):
        if graph_id("AAMk", f"{box}/{letter.id}") == message:
            files = [{"name": name, "isInline": False} for name in letter.files]
            return reply({"value": [*files, {"name": "image001.png", "isInline": True}]})
    raise Stop(404)


# --- Gmail ----------------------------------------------------------------------

_WORD = r"(?:\w+|\{\w+(?: \w+)+\})"
GMAIL = re.compile(
    rf"(?P<words>{_WORD}(?: {_WORD})*) -in:drafts"
    r"(?: after:(?P<since>\d+))?(?: before:(?P<until>\d+))?"
)
LABELS = {"junkemail": "SPAM", "deleteditems": "TRASH", "drafts": "DRAFT"}


def gmail_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


@route("GET", r"/gmail/v1/users/me/profile", "gmail")
def gmail_profile(sim: Simulator, request: Request) -> Response:
    return reply({"emailAddress": sim.company["people"][request.user].mail})


@route("GET", r"/gmail/v1/users/me/messages", "gmail")
def gmail_messages(sim: Simulator, request: Request) -> Response:
    asked = GMAIL.fullmatch(request.one("q"))
    if not asked or not 1 <= int(request.one("maxResults")) <= 500:
        raise Stop(400)
    since, until = int(asked["since"] or 0), int(asked["until"] or 2**40)
    wanted = [{*re.findall(r"\w+", part)} for part in re.findall(_WORD, asked["words"])]
    rows = []
    for letter in letters(sim, request.user, "gmail")[::-1]:
        # It knows words but not how they begin.
        texts = f"{letter.subject} {_named(letter.who)} {letter.text}".casefold()
        known = {*re.findall(r"\w+", texts)}
        if (
            letter.folder not in LABELS
            and since < letter.at.timestamp() < until
            and all(forms & known for forms in wanted)
        ):
            rows.append({"id": gmail_id(letter.id), "threadId": gmail_id(letter.thread)})
    rows = rows[: int(request.one("maxResults"))]
    return reply({"messages": rows} if rows else {"resultSizeEstimate": 0})


def _payload(part: Any) -> dict[str, Any]:
    found = {
        "mimeType": part.get_content_type(),
        "filename": part.get_filename() or "",
        # Google decodes what is encoded in headers.
        "headers": [{"name": name, "value": str(value)} for name, value in part.items()],
    }
    if part.is_multipart():
        return found | {"parts": [_payload(inside) for inside in part.iter_parts()]}
    raw = part.get_payload(decode=True)
    if part.get_filename():
        return found | {"body": {"attachmentId": gmail_id(part.get_filename()), "size": len(raw)}}
    return found | {"body": {"data": base64.urlsafe_b64encode(raw).decode(), "size": len(raw)}}


@route("GET", r"/gmail/v1/users/me/threads/([0-9a-f]+)", "gmail")
def gmail_thread(sim: Simulator, request: Request, key: str) -> Response:
    fields = request.one("fields")
    if (request.one("format"), fields) != ("full", "messages(labelIds,internalDate,payload)"):
        raise Stop(400)
    # Drafts and deleted mails are a part of a conversation here.
    rows = [
        {
            "labelIds": [LABELS.get(letter.folder, "INBOX")],
            "internalDate": str(int(letter.at.timestamp() * 1000)),
            "payload": _payload(written(letter)),
        }
        for letter in letters(sim, request.user, "gmail")
        if gmail_id(letter.thread) == key
    ]
    if not rows:
        raise Stop(404)
    return reply({"messages": rows})

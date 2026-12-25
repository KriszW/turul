"""Company mail, searched in the mailbox as the person who asks. Nothing of it is copied.

One provider file is one mailbox, so that a mailbox can be given, refused and missing on its own.
"""

from __future__ import annotations

import math
import re
from abc import abstractmethod
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any

from pydantic import Field

from ..contracts import Fact
from ..errors import Denied, Invalid, NotFound
from .mailtext import Address, Message, conversation, in_order, page, people, person, subject, tidy
from .sdk import (
    FactProvider,
    FactQuery,
    HttpOptions,
    Search,
    Searchable,
    best,
    items,
    link,
    moment,
    need,
    pick,
    register,
    segment,
)

# How many mails one search lists, and how many more conversations are read than asked for.
LISTED = 200
SPARE = 5
# How many messages of a conversation are read, and how many requests one mailbox gets at once.
MESSAGES = 100
AT_ONCE = 4
DAY = timedelta(days=1)

# When the newest mail that was found in each conversation was sent.
type Hits = dict[str, float]
# The messages of a conversation, and whether there are more.
type Read = tuple[list[Message], bool]


class Mailbox(FactProvider, Searchable):
    """Finds conversations with the search of the mail system, and chooses the best ones here.

    A mail system answers with the newest mails. The words of a question are asked for one by one
    if not enough mails have all of them, and a rare word counts for more than a common one.
    """

    family = "work"
    sensitive = True

    @abstractmethod
    def _hits(self, searches: Sequence[Sequence[str]], query: Search) -> list[Hits]:
        """For each search the conversations with a mail that has all of its words."""

    @abstractmethod
    def _read(self, keys: Sequence[str], files: bool = False) -> list[Read]:
        """Whole conversations. ``files`` asks for the names of attachments too."""

    def facts(self, query: FactQuery) -> list[Fact]:
        return []

    @property
    def _prefix(self) -> str:
        return f"mail {self.name}/"

    def claims(self, ticket: str) -> bool:
        return ticket.startswith(self._prefix)

    def search(self, query: Search) -> list[Fact]:
        words = [*dict.fromkeys(query.words)]
        if not words:
            raise Invalid("mail can only be searched for words")
        (newest,) = self._hits([words], query)
        score = dict.fromkeys(newest, math.inf)
        if len(newest) < query.most and len(words) > 1:
            for hits in self._hits([[word] for word in words], query):
                weight = math.log(1 + LISTED / max(1, len(hits)))
                for key, at in hits.items():
                    score[key] = score.get(key, 0.0) + weight
                    newest[key] = max(at, newest.get(key, 0.0))
        keys = sorted(score, key=lambda key: (-score[key], -newest[key]))[: query.most + SPARE]
        return best(
            (
                self._conversation(key, *read)
                for key, read in zip(keys, self._read(keys), strict=True)
                if any(_inside(message.at, query) for message in read[0])
            ),
            query,
        )

    def item(self, reference: str) -> Fact:
        if self.claims(reference):
            key = reference.removeprefix(self._prefix)
            ((messages, missing),) = self._read([key], files=True)
            if messages:
                return self._conversation(key, messages, missing)
        raise NotFound("this conversation no longer exists, or it is not visible to you")

    def _conversation(self, key: str, messages: Sequence[Message], missing: bool) -> Fact:
        messages = in_order(messages)
        writers = dict.fromkeys(
            who.name for message in messages for who in person("sender", message.sender)
        )
        return self.fact(
            "mail",
            subject(messages[0].subject),
            f"{self._prefix}{key}",
            attributes={"from": ", ".join([*writers][:5]), "messages": len(messages)},
            text=conversation(messages, missing),
            at=messages[-1].at,
            url=messages[-1].url,
            people=people(messages),
        )


def _inside(at: datetime | None, query: Search) -> bool:
    if at is None:
        return not (query.since or query.until)
    return (not query.since or at >= query.since) and (not query.until or at <= query.until)


def _each[A, B](ask: Callable[[A], B], values: Iterable[A]) -> list[B]:
    with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="turul-mail") as pool:
        return [*pool.map(ask, values)]


# --- Microsoft 365 ------------------------------------------------------------


class MicrosoftMailOptions(HttpOptions):
    endpoint: str = "https://graph.microsoft.com/v1.0"
    # ``me``, or the address of a mailbox that others were given access to.
    mailbox: str = Field(
        "me", pattern=r"^(?:me|[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)$"
    )


@register
class MicrosoftMail(Mailbox):
    """Microsoft 365 through Graph, with delegated access only."""

    kind = "microsoft-mail"
    options_model = MicrosoftMailOptions
    PAGE = 10
    MAX_PAGE = 32_000_000
    FIELDS = (
        "id,subject,from,toRecipients,ccRecipients,receivedDateTime,isDraft,hasAttachments,"
        "parentFolderId,body,webLink"
    )
    _KEY = re.compile(r"[A-Za-z0-9_=+/-]{1,400}")

    @property
    def _box(self) -> str:
        name = self.options.mailbox
        return "/me" if name == "me" else f"/users/{segment(name)}"

    def check(self) -> None:
        self.http.json(f"{self._box}/mailFolders/inbox", params={"$select": "id"})

    @cached_property
    def _left_out(self) -> set[str]:
        """Junk and deleted mail. In a shared mailbox these folders can be out of reach."""
        found = set()
        for name in ("junkemail", "deleteditems"):
            try:
                answer = self.http.json(f"{self._box}/mailFolders/{name}", params={"$select": "id"})
            except (Denied, NotFound):
                continue
            found.add(need(answer, "id"))
        return found

    def _counts(self, row: Any) -> bool:
        return not pick(row, "isDraft") and pick(row, "parentFolderId") not in self._left_out

    def _hits(self, searches: Sequence[Sequence[str]], query: Search) -> list[Hits]:
        # Only days can be compared, and in the time zone of the mailbox.
        times = [f"received>={query.since - DAY:%Y-%m-%d}"] if query.since else []
        times += [f"received<={query.until + DAY:%Y-%m-%d}"] if query.until else []
        # Read before the threads start, so that it happens once.
        _ = self._left_out

        def ask(words: Sequence[str]) -> Hits:
            forms = [[f"{form}*" for form in query.forms(word)] for word in words]
            parts = [f"({' OR '.join(some)})" if len(some) > 1 else some[0] for some in forms]
            answer = self.http.json(
                f"{self._box}/messages",
                params={
                    "$search": f'"{" AND ".join(parts + times)}"',
                    "$select": "conversationId,receivedDateTime,isDraft,parentFolderId",
                    "$top": LISTED,
                },
            )
            hits: Hits = {}
            for row in filter(self._counts, items(answer, "value")):
                at = moment(pick(row, "receivedDateTime"))
                key = need(row, "conversationId")
                hits[key] = max(hits.get(key, 0.0), at.timestamp() if at else 0.0)
            return hits

        return _each(ask, searches)

    def _read(self, keys: Sequence[str], files: bool = False) -> list[Read]:
        _ = self._left_out
        return _each(lambda key: self._thread(key, files), keys)

    def _thread(self, key: str, files: bool) -> Read:
        if not self._KEY.fullmatch(key):
            return [], False
        rows: list[Any] = []
        more = True
        while more and len(rows) < MESSAGES:
            answer = self.http.json(
                f"{self._box}/messages",
                params={
                    # What it is sorted by has to be the first thing in the filter.
                    "$filter": "receivedDateTime ge 1970-01-01T00:00:00Z"
                    f" and conversationId eq '{key}'",
                    "$orderby": "receivedDateTime desc",
                    "$select": self.FIELDS,
                    "$top": self.PAGE,
                    "$skip": len(rows),
                },
                max_bytes=self.MAX_PAGE,
            )
            found = items(answer, "value")
            rows += found
            more = bool(found) and bool(pick(answer, "@odata.nextLink"))
        return [self._message(row, files) for row in filter(self._counts, rows)], more

    def _message(self, row: Any, files: bool) -> Message:
        body = str(pick(row, "body", "content", default=""))
        html = str(pick(row, "body", "contentType", default="")).lower() == "html"
        return Message(
            sender=self._address(pick(row, "from")),
            to=tuple(
                self._address(who)
                for field in ("toRecipients", "ccRecipients")
                for who in pick(row, field, default=[])
            ),
            at=moment(pick(row, "receivedDateTime")),
            subject=str(pick(row, "subject", default="")),
            body=page(body) if html else tidy(body),
            attachments=self._files(row) if files and pick(row, "hasAttachments") else (),
            url=link(pick(row, "webLink")),
        )

    @staticmethod
    def _address(value: Any) -> Address:
        found = pick(value, "emailAddress")
        return str(pick(found, "name", default="")), str(pick(found, "address", default=""))

    def _files(self, row: Any) -> tuple[str, ...]:
        answer = self.http.json(
            f"{self._box}/messages/{segment(need(row, 'id'))}/attachments",
            params={"$select": "name,contentType,size,isInline"},
        )
        return tuple(
            str(pick(file, "name", default="without a name"))
            for file in items(answer, "value")
            if not pick(file, "isInline")
        )

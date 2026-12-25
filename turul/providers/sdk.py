"""The Engineering Context Provider SDK: capabilities, options and bounded transport.

An adapter offers what its system can do: ``Shelf`` for texts that can be listed
completely and indexed, ``Searchable`` for things that are searched where they are,
``Tabular`` for logs and metrics, and ``SourceProvider`` for repositories.

A provider is read-only and acts only with the requesting user's credential.
Raise ``Denied`` or ``NotFound`` when the user cannot see something, ``Refused``
when the provider does not know the credential any more, and
``Unavailable`` when the answer is unknown. Never return a partial listing as if
it were complete.
"""

from __future__ import annotations

import json
import math
import re
import ssl
import threading
import time
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from importlib import import_module
from pkgutil import iter_modules
from typing import Any, ClassVar, Literal
from urllib.parse import quote, urlsplit

import httpx

from ..contracts import (
    AwsCredential,
    BasicCredential,
    BearerCredential,
    Contract,
    Credential,
    Fact,
    Party,
)
from ..errors import Denied, Invalid, NotFound, Refused, TooLarge, TurulError, Unavailable
from ..knowledge.passages import plain
from ..web import connect, http_client

Family = Literal["source", "work", "delivery", "cloud", "runtime", "operations"]
CredentialKind = Literal["bearer", "basic", "aws"]
MAX_BYTES = 8_000_000
# The most characters of one ticket, document or discussion, and of one log.
MAX_TEXT = 100_000
MAX_LOG = 1_000_000
MAX_LISTED = 300
RETRY_STATUS = frozenset({429, 502, 503, 504})


def segment(value: object) -> str:
    """Quote one URL path segment so identifiers cannot change the route."""
    return quote(str(value), safe="")


class Transport:
    """HTTP limited to one origin, with no redirects, proxies or ambient credentials."""

    def __init__(
        self,
        base_url: str,
        headers: Mapping[str, str] | None = None,
        *,
        auth: httpx.Auth | None = None,
        verify: ssl.SSLContext | bool = True,
        client: httpx.Client | None = None,
        max_bytes: int = MAX_BYTES,
        sleep: Callable[[float], None] = time.sleep,
        renew: Callable[[], Mapping[str, str]] | None = None,
    ):
        self._base = base_url.rstrip("/")
        self._origin = urlsplit(self._base)[:2]
        self._headers = dict(headers or {})
        self._auth = auth
        self._max = max_bytes
        self._sleep = sleep
        self._client = client or http_client(verify)
        self._renew = renew
        self._renewing = threading.Lock()

    @contextmanager
    def _open(
        self, method: str, url: str, headers: Mapping[str, str], **options: Any
    ) -> Iterator[httpx.Response]:
        """Send a request, and again with a renewed sign-in if the first one has ended."""
        for final in (self._renew is None, True):
            mine = self._headers
            with self._client.stream(
                method, url, headers={**mine, **headers}, auth=self._auth, **options
            ) as response:
                if final or response.status_code != 401:
                    yield response
                    return
            with self._renewing:
                # Another thread may have renewed it since this request was sent.
                if self._headers is mine and self._renew:
                    self._headers = dict(self._renew())

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> tuple[bytes, httpx.Headers]:
        url = path if path.startswith(("https://", "http://")) else self._base + path
        if urlsplit(url)[:2] != self._origin:
            raise Invalid("a provider request tried to leave its configured origin")
        limit = max_bytes or self._max
        attempts = 3 if method == "GET" else 1
        for attempt in range(1, attempts + 1):
            try:
                with self._open(
                    method, url, headers or {}, params=params, json=body, content=content
                ) as response:
                    if response.status_code in RETRY_STATUS and attempt < attempts:
                        self._sleep(_delay(response.headers.get("retry-after"), attempt))
                        continue
                    _raise_for(response.status_code)
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise TooLarge("a provider response exceeded the size limit")
                        chunks.append(chunk)
                    return b"".join(chunks), response.headers
            except httpx.HTTPError:
                if attempt == attempts:
                    # The original text can contain URLs and query values, so drop it.
                    raise Unavailable("a provider could not be reached") from None
                self._sleep(0.2 * attempt)
        raise Unavailable("a provider could not be reached")

    def json(self, path: str, **kwargs: Any) -> Any:
        return _decode(self.request("GET", path, **kwargs)[0])

    def post(self, path: str, body: Any, **kwargs: Any) -> Any:
        return _decode(self.request("POST", path, body=body, **kwargs)[0])

    def tail(self, path: str, keep: int = 20_000, **kwargs: Any) -> str:
        """The end of a log. Logs are large and the failure is usually last."""
        headers = {"Accept": "text/plain", **kwargs.pop("headers", {})}
        url = self._base + path
        kept, size = b"", 0
        try:
            with self._open("GET", url, headers, **kwargs) as response:
                _raise_for(response.status_code)
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > 200_000_000:
                        raise Unavailable("a log is too large to read")
                    kept = (kept + chunk)[-keep:]
        except httpx.HTTPError:
            raise Unavailable("a provider could not be reached") from None
        return kept.decode("utf-8", "replace")

    def bytes(self, path: str, **kwargs: Any) -> bytes:
        return self.request("GET", path, **kwargs)[0]


def _delay(header: str | None, attempt: int) -> float:
    try:
        return min(max(float(header or 0), 0.2 * attempt), 5.0)
    except ValueError:
        return 0.2 * attempt


def _raise_for(status: int) -> None:
    if 200 <= status < 300:
        return
    if status == 401:
        raise Refused
    if status == 403:
        raise Denied("the linked account cannot access this provider resource", "upstream_denied")
    if status in (404, 410):
        raise NotFound("a provider resource is missing or not visible to this account")
    raise Unavailable(f"a provider answered with HTTP {status}")


def _decode(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        raise Unavailable("a provider returned something other than JSON") from None


@dataclass(frozen=True)
class FileEntry:
    path: str
    digest: str
    size: int | None = None


@dataclass(frozen=True)
class Change:
    base: str
    head: str
    title: str = ""


@dataclass(frozen=True)
class FactQuery:
    tickets: tuple[str, ...] = ()
    revisions: Mapping[str, str] = field(default_factory=dict)
    commits: tuple[str, ...] = ()


@dataclass(frozen=True)
class Search:
    """What to look for in another system. Words are plain and stand for their endings too."""

    words: tuple[str, ...]
    since: datetime | None = None
    until: datetime | None = None
    most: int = 10
    # The whole words, with their accents, that a person wrote for each of these beginnings.
    said: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        said = [word for words in self.said.values() for word in words]
        if not all(re.fullmatch(r"\w+", word) for word in (*self.words, *said)):
            raise Invalid("a search can only have plain words")

    def forms(self, word: str, whole: bool = False) -> list[str]:
        """How to ask a system for a word. ``whole`` is for one that does not know beginnings."""
        said = [form for form in self.said.get(word, ()) if form != word]
        return [word, *(form for form in said if whole or not form.startswith(word))]


@dataclass(frozen=True)
class History:
    """Which commits to list, newest first."""

    path: str = ""
    since: datetime | None = None
    until: datetime | None = None
    most: int = 20


@dataclass(frozen=True)
class Table:
    """Something with rows: a table of logs, a prepared query or a metric."""

    name: str
    title: str
    fields: tuple[str, ...]
    # Whether rows can be selected by time.
    timed: bool = True


@dataclass(frozen=True)
class Filter:
    field: str
    op: Literal["is", "not", "has", "over", "under"]
    value: str


@dataclass(frozen=True)
class RowQuery:
    """Rows of one table in a time range. It is all a model can say about a query."""

    table: str
    since: datetime
    until: datetime
    filters: tuple[Filter, ...] = ()
    # Text that must be somewhere in a row.
    text: str = ""
    # Count rows by these fields instead of listing them. ``time`` counts over time.
    group: tuple[str, ...] = ()
    most: int = 100


@dataclass(frozen=True)
class Rows:
    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    # True when there are more rows than these.
    cut: bool = False


@dataclass(frozen=True)
class ProviderEnv:
    """What the host gives a provider. ``credential`` always belongs to the requester.

    ``renew`` replaces a credential that the provider refused, or raises ``Denied``.
    """

    credential: Credential | None = None
    renew: Callable[[Credential], Credential] | None = None
    verify: ssl.SSLContext | bool = True
    check_origin: Callable[[str], str] = lambda url: url
    client: httpx.Client | None = None
    # An encrypted connection to a host and port, for systems that do not speak HTTP.
    connect: Callable[[str, int], ssl.SSLSocket] = connect
    p4_path: str = "p4"
    source: Callable[[str], SourceProvider] | None = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep


class Options(Contract):
    pass


class HttpOptions(Options):
    endpoint: str


class Provider(ABC):
    kind: ClassVar[str]
    family: ClassVar[Family]
    capability: ClassVar[Literal["snapshot", "facts"]]
    accepts: ClassVar[tuple[CredentialKind, ...]] = ("bearer",)
    options_model: ClassVar[type[Options]]
    sensitive: ClassVar[bool] = False
    production_ready: ClassVar[bool] = True

    def __init__(self, name: str, options: Any, env: ProviderEnv):
        self.name = name
        self.options = options
        self.env = env
        if self.accepts and env.credential is None:
            raise Denied(f"link an account for '{name}' first", "account_not_linked")
        if env.credential is not None and env.credential.kind not in self.accepts:
            raise Denied(f"'{name}' does not accept this kind of credential", "account_kind")
        self.http = self._transport() if isinstance(options, HttpOptions) else None

    def _transport(self) -> Transport:
        self.env.check_origin(self.options.endpoint)
        return Transport(
            self.options.endpoint,
            self._headers(),
            auth=self._auth(),
            verify=self.env.verify,
            client=self.env.client,
            sleep=self.env.sleep,
            renew=self._renewed if self.env.renew and self.env.credential else None,
        )

    def _renewed(self) -> dict[str, str]:
        assert self.env.renew and self.env.credential
        self.env = replace(self.env, credential=self.env.renew(self.env.credential))
        return self._headers()

    def _headers(self) -> dict[str, str]:
        if isinstance(self.env.credential, BearerCredential):
            token = self.env.credential.token.get_secret_value()
            return {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        return {"Accept": "application/json"}

    def _auth(self) -> httpx.Auth | None:
        credential = self.env.credential
        if isinstance(credential, BasicCredential):
            return httpx.BasicAuth(credential.username, credential.password.get_secret_value())
        return None

    @classmethod
    def endpoints(cls, options: Any) -> Iterable[str]:
        return (options.endpoint,) if isinstance(options, HttpOptions) else ()

    @abstractmethod
    def check(self) -> None:
        """Confirm the credential can currently read the configured scope."""

    def reach(self) -> None:
        """Confirm the person can still read here, even if parts of the scope are missing."""
        self.check()

    def item(self, reference: str) -> Fact:
        """One thing again, as this person sees it now."""
        raise NotFound("this cannot be opened")

    def fact(self, kind: str, title: str, reference: str, **values: Any) -> Fact:
        return Fact(
            provider=self.name,
            kind=kind,
            title=title[:300],
            reference=reference[:500],
            observed_at=self.env.now(),
            sensitive=values.pop("sensitive", self.sensitive),
            **values,
        )


class Shelf(Provider):
    """Texts that can be listed completely, so that they can be indexed."""

    @abstractmethod
    def current(self) -> str:
        """Identifies the listing as it is now."""

    @abstractmethod
    def files(self, revision: str) -> list[FileEntry]:
        """The complete listing, or an error. Digests identify content."""

    @abstractmethod
    def read(self, revision: str, entry: FileEntry) -> bytes: ...


class Searchable(Provider):
    """Things that are searched in their own system and never copied."""

    @abstractmethod
    def search(self, query: Search) -> list[Fact]:
        """The best matches. Their references can be opened with ``item``."""


class Tabular(Provider):
    """Logs and metrics. Queries are built here, from tables that the operator approved."""

    @abstractmethod
    def tables(self) -> list[Table]: ...

    @abstractmethod
    def rows(self, query: RowQuery) -> Rows: ...

    def table(self, query: RowQuery) -> Table:
        """The table of a query, after checking that the query fits it."""
        found = next((table for table in self.tables() if table.name == query.table), None)
        if found is None:
            raise Invalid(f"'{self.name}' has no such table")
        used = {item.field for item in query.filters} | {*query.group} - {"time"}
        if unknown := sorted(used - {*found.fields}):
            raise Invalid(f"'{query.table}' has no field '{unknown[0]}'")
        if query.until <= query.since:
            raise Invalid("a time range must end after it starts")
        return found


class SourceProvider(Shelf):
    """Pinned revisions and their files. A revision is an opaque, immutable string."""

    family = "source"
    capability = "snapshot"

    @property
    @abstractmethod
    def default_ref(self) -> str: ...

    @abstractmethod
    def resolve(self, ref: str) -> str:
        """Turn a branch, tag, label or revision into an immutable revision."""

    @abstractmethod
    def common(self, base: str, head: str) -> str:
        """The revision a change should be compared against."""

    @abstractmethod
    def change(self, number: int) -> Change: ...

    @abstractmethod
    def history(self, query: History) -> list[Fact]:
        """Commits of the default branch, with their messages."""

    @abstractmethod
    def commit(self, revision: str) -> Fact: ...

    def discussion(self, number: int) -> Fact:
        """A proposed change with its description and what was said about it."""
        raise NotFound("this source has no numbered changes")

    def current(self) -> str:
        return self.resolve(self.default_ref)

    def told(
        self,
        revision: str,
        message: str,
        who: list[Party],
        at: datetime | None,
        url: str | None = None,
        files: Sequence[str] | None = None,
    ) -> Fact:
        """A commit as a fact. ``files`` are lines that say what happened to each file."""
        message = message.strip()
        parts = [message]
        if files is not None:
            parts += ["", "Files:", *files[:MAX_LISTED]]
            if len(files) >= MAX_LISTED:
                parts.append("[there can be more files]")
        return self.fact(
            "commit",
            message.partition("\n")[0] or revision[:12],
            f"commit {revision}",
            attributes={"author": who[0].name if who else "", "revision": revision[:12]},
            text=clip("\n".join(parts)),
            at=at,
            url=url,
            people=who,
            source=self.name,
        )

    def talked(
        self,
        number: int,
        title: str,
        state: str,
        who: list[Party],
        at: datetime | None,
        body: str,
        remarks: Iterable[Remark],
        url: str | None = None,
        cut: bool = False,
    ) -> Fact:
        """A proposed change and its discussion as a fact, oldest remark first."""
        said = sorted(remarks, key=lambda item: item.at or datetime.min.replace(tzinfo=UTC))
        parts = [body.strip(), *(item.text() for item in said if item.body.strip())]
        if cut:
            parts.append("[there are more remarks]")
        return self.fact(
            "change",
            title or f"Change {number}",
            f"change {number}",
            attributes={"author": who[0].name if who else "", "state": state},
            text=clip("\n\n".join(part for part in parts if part)),
            at=at,
            url=url,
            people=[*who, *(person for item in said for person in item.who)],
            source=self.name,
        )

    def item(self, reference: str) -> Fact:
        kind, _, name = reference.partition(" ")
        if kind == "commit" and name:
            return self.commit(name)
        if kind == "change" and name.isdecimal():
            return self.discussion(int(name))
        raise NotFound("this cannot be opened")

    def check(self) -> None:
        self.resolve(self.default_ref)


class FactProvider(Provider):
    capability = "facts"

    def claims(self, ticket: str) -> bool:
        """Whether this provider is the authority for a ticket key."""
        return False

    @abstractmethod
    def facts(self, query: FactQuery) -> list[Fact]:
        """How things are now. Without a commit, what is most recent."""

    def item(self, reference: str) -> Fact:
        for fact in self.facts(FactQuery()):
            if fact.reference == reference:
                return fact
        raise NotFound("this no longer exists, or it is not visible to you")


_REGISTRY: dict[str, type[Provider]] = {}


def register[P: type[Provider]](cls: P) -> P:
    """Register a trusted adapter shipped with the installation."""
    for attribute in ("kind", "family", "capability", "options_model"):
        if not getattr(cls, attribute, None):
            raise TypeError(f"{cls.__name__} must declare {attribute}")
    if cls.kind in _REGISTRY:
        raise TypeError(f"provider kind '{cls.kind}' is already registered")
    expected = SourceProvider if cls.capability == "snapshot" else FactProvider
    if not issubclass(cls, expected):
        raise TypeError(f"{cls.__name__} declares a capability it does not implement")
    _REGISTRY[cls.kind] = cls
    return cls


def provider_kinds() -> dict[str, type[Provider]]:
    package = import_module(__package__)
    for module in iter_modules(package.__path__):
        import_module(f"{__package__}.{module.name}")
    return dict(_REGISTRY)


def match_any(path: str, patterns: Iterable[str]) -> bool:
    """Glob match where ``**/`` also matches zero directories."""
    return any(
        fnmatchcase(path, pattern) or fnmatchcase(path, pattern.replace("**/", ""))
        for pattern in patterns
    )


def moment(value: Any) -> datetime | None:
    """A time from an answer: ISO text or seconds since 1970."""
    try:
        if isinstance(value, int | float) or (isinstance(value, str) and value.isdecimal()):
            return datetime.fromtimestamp(float(value), UTC)
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def link(value: Any) -> str | None:
    """An address from an answer that is safe to offer to a person."""
    text = str(value or "")
    good = text.startswith(("https://", "http://")) and text.isprintable() and len(text) < 2000
    return text if good and " " not in text else None


def party(role: str, name: Any, *aliases: Any) -> list[Party]:
    """A person, if an answer names one. The first name that exists is the main one."""
    names = list(dict.fromkeys(str(item).strip() for item in (name, *aliases) if item))
    return [Party(role=role, name=names[0], aliases=names[1:])] if names and names[0] else []


def clip(text: str, most: int = MAX_TEXT) -> str:
    """Text up to a length, which says so when some of it is missing."""
    return text if len(text) <= most else f"{text[:most]}\n[cut after {most} characters]"


@dataclass(frozen=True)
class Remark:
    """Something somebody said about a ticket or a change."""

    who: list[Party]
    at: datetime | None
    body: str
    # What it is about, such as a line of a file.
    about: str = ""

    def text(self) -> str:
        when = self.at.strftime("%Y-%m-%d %H:%M") if self.at else ""
        parts = [self.who[0].name if self.who else "", when, self.about]
        return f"--- {', '.join(part for part in parts if part)}\n{self.body.strip()}"


def _body(fact: Fact) -> str:
    return " ".join([fact.reference, *map(str, fact.attributes.values()), fact.text or ""])


def best(facts: Iterable[Fact], query: Search) -> list[Fact]:
    """The facts with the rarest words of a search first, and the newest of equal ones."""
    found = [*facts]
    texts = [(plain(fact.title).casefold(), plain(_body(fact)).casefold()) for fact in found]
    total = [0.0] * len(found)
    for word in {plain(word).casefold() for word in query.words}:
        begins = re.compile(rf"(?<![^\W_]){re.escape(word)}")
        hits = [2 * bool(begins.search(t)) + bool(begins.search(b)) for t, b in texts]
        weight = math.log(1 + len(found) / max(1, sum(map(bool, hits))))
        total = [score + weight * hit for score, hit in zip(total, hits, strict=True)]
    newest = [fact.at.timestamp() if fact.at else 0.0 for fact in found]
    order = sorted(range(len(found)), key=lambda n: (-total[n], -newest[n]))
    return [found[n] for n in order[: query.most]]


def width(query: RowQuery) -> timedelta:
    """How much time one step of a count over time covers, for at most 60 steps."""
    span = query.until - query.since
    for minutes in (1, 5, 15, 60, 360, 1440):
        if span <= timedelta(minutes=60 * minutes):
            return timedelta(minutes=minutes)
    return timedelta(days=math.ceil(span / timedelta(days=60)))


def select(
    title: str,
    fields: Sequence[str],
    rows: Iterable[Mapping[str, Any]],
    query: RowQuery,
    cut: bool = False,
) -> Rows:
    """Filter, count and bound rows of a system that cannot do it. The newest come first."""
    kept = [row for row in rows if _fits(row, query)]
    if query.group:
        step = width(query).total_seconds()

        def key(row: Mapping[str, Any]) -> tuple[Any, ...]:
            return tuple(
                iso(moment(row["time"].timestamp() // step * step) or row["time"])
                if name == "time" and row.get("time")
                else row.get(name)
                for name in query.group
            )

        counts = Counter(map(key, kept)).most_common()
        if "time" in query.group:
            counts.sort(key=lambda item: str(item[0][query.group.index("time")]))
        found = [(*names, count) for names, count in counts]
        columns = (*query.group, "count")
    else:
        kept.sort(key=lambda row: row.get("time") or query.since, reverse=True)
        columns = tuple(fields)
        found = [tuple(row.get(name) for name in fields) for row in kept[: query.most + 1]]
    return Rows(title, columns, tuple(found[: query.most]), cut or len(found) > query.most)


def _fits(row: Mapping[str, Any], query: RowQuery) -> bool:
    if (at := row.get("time")) and not query.since <= at <= query.until:
        return False
    if query.text and not any(
        query.text.casefold() in str(value).casefold() for value in row.values()
    ):
        return False
    return all(_holds(str(row.get(item.field, "")).casefold(), item) for item in query.filters)


def _holds(value: str, item: Filter) -> bool:
    wanted = item.value.casefold()
    if item.op in ("over", "under"):
        try:
            return float(value) > number(item) if item.op == "over" else float(value) < number(item)
        except ValueError:
            return False
    return {"is": value == wanted, "not": value != wanted, "has": wanted in value}[item.op]


def number(item: Filter) -> float:
    try:
        found = float(item.value)
    except ValueError:
        found = math.nan
    if not math.isfinite(found):
        raise Invalid(f"'{item.field}' can only be compared with a number")
    return found


def pick(value: Any, *keys: str | int, default: Any = None) -> Any:
    """Walk untrusted JSON without assuming its shape."""
    for key in keys:
        if isinstance(value, dict) and isinstance(key, str):
            value = value.get(key)
        elif isinstance(value, list) and isinstance(key, int) and -len(value) <= key < len(value):
            value = value[key]
        else:
            return default
    return default if value is None else value


def need(value: Any, *keys: str | int) -> str:
    found = pick(value, *keys)
    if not isinstance(found, str | int) or found == "":
        raise Unavailable("a provider response is missing a required field")
    return str(found)


def items(value: Any, *keys: str | int) -> list[Any]:
    found = pick(value, *keys) if keys else value
    if not isinstance(found, list):
        raise Unavailable("a provider response is missing a required list")
    return found


__all__ = [
    "AwsCredential",
    "BasicCredential",
    "BearerCredential",
    "Change",
    "FactProvider",
    "FactQuery",
    "FileEntry",
    "Filter",
    "History",
    "HttpOptions",
    "Options",
    "Provider",
    "ProviderEnv",
    "Remark",
    "RowQuery",
    "Rows",
    "Search",
    "Searchable",
    "Shelf",
    "SourceProvider",
    "Table",
    "Tabular",
    "Transport",
    "TurulError",
    "best",
    "clip",
    "iso",
    "items",
    "link",
    "match_any",
    "moment",
    "need",
    "number",
    "party",
    "pick",
    "provider_kinds",
    "register",
    "segment",
    "select",
    "width",
]

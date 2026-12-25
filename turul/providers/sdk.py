"""The Engineering Context Provider SDK: capabilities, options and bounded transport.

A provider is read-only and acts only with the requesting user's credential.
Raise ``Denied`` or ``NotFound`` when the user cannot see something, ``Refused``
when the provider does not know the credential any more, and
``Unavailable`` when the answer is unknown. Never return a partial listing as if
it were complete.
"""

from __future__ import annotations

import json
import ssl
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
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
)
from ..errors import Denied, Invalid, NotFound, Refused, TooLarge, TurulError, Unavailable
from ..web import http_client

Family = Literal["source", "work", "delivery", "cloud", "runtime", "operations"]
CredentialKind = Literal["bearer", "basic", "aws"]
MAX_BYTES = 8_000_000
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
class ProviderEnv:
    """What the host gives a provider. ``credential`` always belongs to the requester.

    ``renew`` replaces a credential that the provider refused, or raises ``Denied``.
    """

    credential: Credential | None = None
    renew: Callable[[Credential], Credential] | None = None
    verify: ssl.SSLContext | bool = True
    check_origin: Callable[[str], str] = lambda url: url
    client: httpx.Client | None = None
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


class SourceProvider(Provider):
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
    def files(self, revision: str) -> list[FileEntry]:
        """The complete listing, or an error. Digests identify content."""

    @abstractmethod
    def read(self, revision: str, entry: FileEntry) -> bytes: ...

    def check(self) -> None:
        self.resolve(self.default_ref)


class FactProvider(Provider):
    capability = "facts"

    def claims(self, ticket: str) -> bool:
        """Whether this provider is the authority for a ticket key."""
        return False

    @abstractmethod
    def facts(self, query: FactQuery) -> list[Fact]: ...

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
    "HttpOptions",
    "Options",
    "Provider",
    "ProviderEnv",
    "SourceProvider",
    "Transport",
    "TurulError",
    "items",
    "match_any",
    "need",
    "pick",
    "provider_kinds",
    "register",
    "segment",
]

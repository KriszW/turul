"""The only outbound HTTP boundary for engineering context adapters."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from turul.transport import tls

MIB = 1024 * 1024
MAX_FILES = 256
MAX_FILE_BYTES = MIB
MAX_FACTS = 100


class ProviderError(ValueError):
    """Safe for the caller: never include URLs, upstream messages or credentials."""


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Snapshot(BaseModel):
    files: dict[str, str] = Field(max_length=MAX_FILES)
    revision: str = Field(min_length=1)


class Facts(BaseModel):
    facts: list[dict[str, JsonValue]] = Field(max_length=MAX_FACTS)
    sensitive: bool = True


def segment(value: str) -> str:
    if not value or value in (".", "..") or "\\" in value:
        raise ProviderError("Invalid provider path segment")
    return quote(value, safe="")


class Reader:
    """One fetch, one origin, one user's credential, one cumulative byte limit."""

    def __init__(self, transport: httpx.AsyncBaseTransport, endpoint: str, token: str):
        url = httpx.URL(endpoint)
        if (
            url.scheme != "https"
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or "\\" in endpoint
            or "?" in endpoint
            or "#" in endpoint
        ):
            raise ProviderError("Provider endpoint must be a clean HTTPS base URL")
        self.endpoint = str(url).rstrip("/")
        self.token = token
        self._transport = transport
        self._remaining = 16 * MIB

    async def read(
        self,
        path: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        auth: dict | None = None,
        query_body: bytes | None = None,
        limit: int = 4 * MIB,
    ) -> bytes:
        if not path.startswith("/") or "?" in path or "#" in path or "\\" in path:
            raise ProviderError("Invalid provider request path")
        if auth is None:
            auth = {"Authorization": f"Bearer {self.token}"}
        request = httpx.Request(
            "GET" if query_body is None else "POST",
            self.endpoint + path,
            params=params,
            headers={"Accept-Encoding": "identity", **(headers or {}), **auth},
            content=query_body,
            extensions={"timeout": {"connect": 5, "read": 10, "write": 10, "pool": 5}},
        )
        # Use the transport directly: no URL logging, cookies, redirects or ambient auth.
        response = await self._transport.handle_async_request(request)
        try:
            if response.status_code != 200:
                raise ProviderError(f"Provider returned HTTP {response.status_code}")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ProviderError("Unexpected response encoding")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                self._remaining -= len(chunk)
                if self._remaining < 0 or len(data) + len(chunk) > limit:
                    raise ProviderError("Provider response too large")
                data.extend(chunk)
            return bytes(data)
        finally:
            await response.aclose()

    async def json(self, path: str, **kwargs):
        raw = await self.read(path, **kwargs)
        return json.loads(raw.decode("utf-8-sig"))


kinds: set[str] = set()
_adapters: dict[str, tuple[type[Options], Callable, type[Snapshot] | type[Facts]]] = {}


def register[T: Options](
    name: str, options: type[T], *, result: type[Snapshot] | type[Facts] = Facts
):
    """Register a trusted adapter once at application startup."""

    def decorator(adapter: Callable[[Reader, T, str | None], Awaitable[Snapshot | Facts]]):
        if name in _adapters or name == "local-git" or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
            raise ValueError("Invalid or duplicate provider kind")
        if result not in (Snapshot, Facts):
            raise ValueError("Invalid provider capability")
        _adapters[name] = (options, adapter, result)
        kinds.add(name)
        return adapter

    return decorator


def configure(kind: str, options: dict):
    """Resolve a trusted registration without opening a connection."""
    if kind not in _adapters:
        raise ProviderError("Unsupported provider")
    model, adapter, capability = _adapters[kind]
    try:
        return model.model_validate(options), adapter, capability
    except ValidationError:
        raise ProviderError("Invalid provider options") from None


async def fetch(
    kind: str, endpoint: str, options: dict, token: str, revision: str | None = None
) -> dict:
    if not isinstance(token, str) or not token.strip():
        raise ProviderError("Delegated credential required")
    config, adapter, capability = configure(kind, options)
    try:
        async with (
            asyncio.timeout(90),
            httpx.AsyncHTTPTransport(trust_env=False, verify=tls()) as transport,
        ):
            reader = Reader(transport, endpoint, token)
            result = await adapter(reader, config, revision)
            if not isinstance(result, capability):
                raise ProviderError("Invalid provider result")
            payload = result.model_dump(mode="json")
            if len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()) > 16 * MIB:
                raise ProviderError("Provider result too large")
            return payload
    except ProviderError:
        raise
    except (httpx.HTTPError, TimeoutError, OSError):
        raise ProviderError("Provider connection failed") from None
    except (ValueError, TypeError, LookupError, AttributeError, RecursionError, httpx.InvalidURL):
        raise ProviderError("Invalid provider request or response") from None

"""What happens to every HTTP request before and after its endpoint.

The caller is identified before the body is read, so nobody without an account can make
the server hold or parse one. Errors never repeat what was sent.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .contracts import ErrorBody, ErrorResponse
from .errors import TurulError
from .identity import Principal
from .logs import failure

log = logging.getLogger("turul.api")
OPEN = frozenset({"/health", "/ready", "/v1/auth"})
# These can have the files that somebody has changed and not committed.
LARGE = frozenset({"/v1/reviews", "/v1/lookups", "/v1/agents/lookups"})
MAX_BODY = 24_000_000
SMALL_BODY = 64_000
BODY_SECONDS = 60
HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
)


def problem(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body.model_dump(), status, headers)


class Boundary:
    def __init__(self, app: ASGIApp, authenticate: Callable[[str | None], Principal]):
        self._app = app
        self._authenticate = authenticate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started, status = time.monotonic(), 0
        request = uuid4().hex

        async def answer(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                extra = [*HEADERS, (b"x-request-id", request.encode())]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        try:
            await self._handle(scope, receive, answer)
        except Exception as error:
            log.error("a request failed unexpectedly", extra={"request": request, **failure(error)})
            if not status:
                message = "Something unexpected went wrong. The server log has the details."
                await problem(500, "internal", message)(scope, receive, answer)
        finally:
            log.info(
                "request",
                extra={
                    "request": request,
                    "method": scope["method"],
                    # The template, because paths hold IDs and names.
                    "route": getattr(scope.get("route"), "path", "unmatched"),
                    "status": status,
                    "seconds": round(time.monotonic() - started, 3),
                },
            )

    async def _handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"] not in OPEN:
            header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
            try:
                person = await run_in_threadpool(self._authenticate, header)
            except TurulError as error:
                await problem(error.status, error.code, error.message)(scope, receive, send)
                return
            scope.setdefault("state", {})["principal"] = person
        limit = MAX_BODY if scope["path"] in LARGE else SMALL_BODY
        try:
            async with asyncio.timeout(BODY_SECONDS):
                body = await self._body(receive, limit)
        except ConnectionAbortedError:
            return
        except TimeoutError:
            await problem(408, "too_slow", "the request did not arrive in time")(
                scope, receive, send
            )
            return
        if body is None:
            await problem(413, "too_large", "the request is too large")(scope, receive, send)
            return
        messages = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> Message:
            return messages.pop() if messages else await receive()

        await self._app(scope, replay, send)

    @staticmethod
    async def _body(receive: Receive, limit: int) -> bytes | None:
        parts, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                raise ConnectionAbortedError
            parts.append(message.get("body", b""))
            size += len(parts[-1])
            if size > limit:
                return None
            if not message.get("more_body"):
                return b"".join(parts)


__all__ = ["Boundary", "problem"]

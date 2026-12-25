"""Models through the GitHub Copilot SDK.

The SDK starts a local agent runtime. Turul gives it no tools, files, instructions or
stored sessions, and performs the model request itself, so the runtime can neither
retry a paid call nor add anything to what the privacy boundary approved.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import ssl
import tempfile
from typing import Any
from urllib.parse import urlsplit

import httpx
from copilot import CopilotClient, CopilotRequestHandler, RuntimeConnection

from ..errors import PrivacyViolation
from ..settings import Settings
from ..workspace import ModelFile
from .types import PROBLEMS, TIMEOUT, Completion, ModelError, Rejected, Usage, rejection

ENVIRONMENT = {"SYSTEMROOT", "PATH", "TEMP", "TMP", "TMPDIR", "LOCALAPPDATA", "HOME", "LANG"}
_CLOCK = re.compile(r"<current_datetime>[0-9T:.+Z-]{10,40}</current_datetime>\s*")
# Model names, roles, modes and similar settings. Nothing longer or with spaces.
_SETTING = re.compile(r"[A-Za-z0-9_.:/@-]{1,64}")
_MODEL_PATHS = ("/messages", "/chat/completions", "/responses")
_ADDED = "the Copilot runtime added content to a model request"


def approve(body: bytes, system: str, payload: str, schema: dict[str, Any]) -> bytes:
    """The runtime's request, reduced to what was sealed, or a privacy violation."""
    complete = False

    def visit(value: Any) -> Any:
        nonlocal complete
        if value == schema:
            return value
        if isinstance(value, dict):
            if value.get("tools") or not all(_SETTING.fullmatch(key) for key in value):
                raise PrivacyViolation(_ADDED)
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        if not isinstance(value, str):
            return value
        # The runtime prefixes the local time. A model does not need it.
        if value == payload or _CLOCK.sub("", value, count=1) == payload:
            complete = True
            return payload
        if value == system or _SETTING.fullmatch(value):
            return value
        raise PrivacyViolation(_ADDED)

    try:
        found = visit(json.loads(body))
    except ValueError:
        raise PrivacyViolation("the Copilot runtime sent an unreadable model request") from None
    if not complete:
        raise PrivacyViolation("the Copilot runtime dropped part of a model request")
    return json.dumps(found, separators=(",", ":")).encode()


class _Exit(CopilotRequestHandler):
    """The one way out of the runtime for model requests."""

    def __init__(self, adapter: CopilotAdapter, http: httpx.AsyncClient, *approved: Any):
        self._adapter = adapter
        self._http = http
        self._approved = approved
        self.sent = False
        self.failure: Exception | None = None

    def _stop(self, failure: Exception) -> httpx.Response:
        self.failure = self.failure or failure
        # A plain client error makes the runtime give up instead of retrying.
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": "stopped"}}
        return httpx.Response(400, json=body)

    async def send_request(self, request: httpx.Request, ctx: Any) -> httpx.Response:
        try:
            self._adapter.check(str(request.url))
            path = urlsplit(str(request.url)).path
            if request.method != "POST" or not path.endswith(_MODEL_PATHS):
                raise PrivacyViolation("the Copilot runtime made an unexpected model request")
            body = approve(await request.aread(), *self._approved)
        except Exception as error:
            return self._stop(error)
        if self.sent:
            return self._stop(ModelError("the model did not give a usable answer"))
        headers = httpx.Headers(request.headers)
        for name in ("content-length", "host", "content-encoding", "transfer-encoding"):
            headers.pop(name, None)
        self.sent = True
        try:
            response = await self._http.send(
                self._http.build_request("POST", request.url, headers=headers, content=body),
                stream=True,
            )
        except (httpx.ConnectError, httpx.ProxyError):
            return self._stop(Rejected("the model service cannot be reached", temporary=True))
        except httpx.TimeoutException:
            return self._stop(ModelError("the model did not answer in time"))
        except httpx.HTTPError:
            return self._stop(ModelError("the connection to the model was lost"))
        if response.status_code != 200:
            await response.aclose()
            return self._stop(rejection(response.status_code, response.headers.get("retry-after")))
        return response

    async def open_websocket(self, ctx: Any) -> Any:
        self.failure = self.failure or PrivacyViolation(
            "the Copilot runtime tried to open a socket"
        )
        raise self.failure


class CopilotAdapter:
    sdk = "copilot"

    def __init__(self, settings: Settings, model: ModelFile, key: str, transport: Any = None):
        self.model = model.model
        self._options = model
        self._settings = settings
        self._key = key
        self._transport = transport
        if model.endpoint:
            settings.check_origin(model.endpoint)

    def close(self) -> None:
        """Nothing outlives a call."""

    def check(self, url: str) -> None:
        origin = self._settings.check_origin(url)
        expected = self._options.endpoint
        if expected and origin != self._settings.check_origin(expected):
            raise PrivacyViolation("the Copilot runtime called an unexpected endpoint")

    def complete(self, system: str, payload: str, schema: type[Any]) -> Completion:
        return asyncio.run(self._complete(system, payload, schema.model_json_schema()))

    async def _complete(self, system: str, payload: str, schema: dict[str, Any]) -> Completion:
        verify: ssl.SSLContext | bool = True
        if self._settings.ca_file:
            verify = ssl.create_default_context(cafile=self._settings.ca_file)
        limits = httpx.Timeout(TIMEOUT, connect=15)
        events: list[Any] = []
        with tempfile.TemporaryDirectory("-turul", ignore_cleanup_errors=True) as folder:
            async with httpx.AsyncClient(
                trust_env=False,
                verify=verify,
                proxy=self._settings.proxy,
                timeout=limits,
                transport=self._transport,
            ) as http:
                way_out = _Exit(self, http, system, payload, schema)
                client = self._client(folder, way_out)
                try:
                    await client.start()
                    text = await self._ask(client, system, payload, schema, events)
                except Exception as error:
                    raise way_out.failure or self._explain(error, way_out.sent) from None
                finally:
                    # The runtime is discarded either way.
                    with contextlib.suppress(Exception):
                        await client.stop()
        if way_out.failure:
            raise way_out.failure
        reason = next((e.finish_reason for e in reversed(events) if e.finish_reason), "")
        return Completion(text, _usage(events), PROBLEMS.get(str(getattr(reason, "value", reason))))

    @staticmethod
    def _explain(error: Exception, sent: bool) -> Exception:
        if isinstance(error, TimeoutError):
            return ModelError("the model did not answer in time")
        if not sent:
            return Rejected("the Copilot runtime is not usable", temporary=False)
        return ModelError("the Copilot runtime failed")

    def _client(self, folder: str, way_out: _Exit) -> CopilotClient:
        runtime = self._settings.copilot_runtime
        env = {name: value for name, value in os.environ.items() if name.upper() in ENVIRONMENT}
        if self._settings.proxy:
            env["HTTPS_PROXY"] = self._settings.proxy
        return CopilotClient(
            mode="empty",
            use_logged_in_user=False,
            github_token=None if self._options.endpoint else self._key,
            working_directory=folder,
            base_directory=folder,
            env=env,
            connection=RuntimeConnection.for_stdio(path=str(runtime)) if runtime else None,
            request_handler=way_out,
        )

    async def _ask(
        self,
        client: CopilotClient,
        system: str,
        payload: str,
        schema: dict[str, Any],
        events: list[Any],
    ) -> str:
        provider: Any = None
        if self._options.endpoint:
            provider = {
                "type": "anthropic",
                "base_url": self._options.endpoint,
                "api_key": self._key,
                "max_output_tokens": self._options.max_output_tokens,
            }

        def observe(event: Any) -> None:
            if type(event.data).__name__ == "AssistantUsageData":
                events.append(event.data)

        session = await client.create_session(
            model=self.model,
            provider=provider,
            reasoning_effort=self._options.effort,
            system_message={"mode": "replace", "content": system},
            available_tools=[],
            enable_config_discovery=False,
            enable_file_hooks=False,
            enable_host_git_operations=False,
            enable_session_store=False,
            enable_session_telemetry=False,
            enable_skills=False,
            infinite_sessions={"enabled": False},
            memory={"enabled": False},
            skip_custom_instructions=True,
            streaming=False,
            on_event=observe,
        )
        answer = await session.send_and_wait(payload, response_schema=schema, timeout=TIMEOUT)
        text = getattr(getattr(answer, "data", None), "content", None)
        return text if isinstance(text, str) else ""


def _usage(events: list[Any]) -> Usage:
    def total(name: str) -> int | None:
        found = [getattr(item, name) for item in events if getattr(item, name) is not None]
        return sum(found) if found else None

    billed = [item.copilot_usage for item in events if item.copilot_usage]
    return Usage(
        input_tokens=total("input_tokens"),
        output_tokens=total("output_tokens"),
        cache_read_tokens=total("cache_read_tokens"),
        cache_write_tokens=total("cache_write_tokens"),
        ai_credits=sum(item.total_nano_aiu for item in billed) / 1e9 if billed else None,
    )

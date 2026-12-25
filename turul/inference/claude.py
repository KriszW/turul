"""Claude through the Anthropic SDK."""

from __future__ import annotations

import ssl
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2

from ..settings import Settings
from ..workspace import ModelFile
from .types import PROBLEMS, TIMEOUT, Completion, ModelError, Rejected, Usage, rejection

ENDPOINT = "https://api.anthropic.com"

HEADERS = {
    "accept",
    "accept-encoding",
    "anthropic-version",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "host",
    "user-agent",
}


def _only_needed_headers(key: str) -> Callable[[httpx2.Request], None]:
    """The SDK adds details of this machine, and its environment can add or replace headers."""

    def clean(request: httpx2.Request) -> None:
        for name in set(request.headers) - HEADERS:
            del request.headers[name]
        request.headers["authorization"] = f"Bearer {key}"

    return clean


class ClaudeAdapter:
    sdk = "anthropic"

    def __init__(self, settings: Settings, model: ModelFile, key: str, transport: Any = None):
        self.model = model.model
        self._options = model
        endpoint = model.endpoint or ENDPOINT
        settings.check_origin(endpoint)
        verify: ssl.SSLContext | bool = True
        if settings.ca_file:
            verify = ssl.create_default_context(cafile=settings.ca_file)
        self._client = anthropic.Anthropic(
            api_key=key,
            base_url=endpoint,
            max_retries=0,
            timeout=TIMEOUT,
            http_client=httpx2.Client(
                trust_env=False,
                follow_redirects=False,
                verify=verify,
                proxy=settings.proxy,
                timeout=httpx2.Timeout(TIMEOUT, connect=15),
                event_hooks={"request": [_only_needed_headers(key)]},
                transport=transport,
            ),
        )

    def complete(self, system: str, payload: str, schema: type[Any]) -> Completion:
        output: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        }
        if self._options.effort:
            output["effort"] = self._options.effort
        try:
            message = self._client.messages.create(
                model=self.model,
                max_tokens=self._options.max_output_tokens,
                system=system,
                messages=[{"role": "user", "content": payload}],
                output_config=output,  # type: ignore[arg-type]
            )
        except anthropic.APIStatusError as error:
            raise rejection(error.status_code, error.response.headers.get("retry-after")) from None
        except anthropic.APITimeoutError:
            raise ModelError("the model did not answer in time") from None
        except anthropic.APIConnectionError as error:
            if isinstance(error.__cause__, (httpx2.ConnectError, httpx2.ProxyError)):
                raise Rejected("the model service cannot be reached", temporary=True) from None
            raise ModelError("the connection to the model was lost") from None
        except (anthropic.AnthropicError, ValueError):
            raise ModelError("the model service gave an invalid response") from None
        try:
            usage = Usage(
                input_tokens=message.usage.input_tokens,
                output_tokens=message.usage.output_tokens,
                cache_read_tokens=message.usage.cache_read_input_tokens,
                cache_write_tokens=message.usage.cache_creation_input_tokens,
            )
            text = "".join(block.text for block in message.content if block.type == "text")
        except (AttributeError, TypeError):
            raise ModelError("the model service gave an invalid response") from None
        return Completion(text, usage, PROBLEMS.get(message.stop_reason or ""))

    def close(self) -> None:
        self._client.close()

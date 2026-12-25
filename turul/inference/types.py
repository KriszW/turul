"""What an SDK adapter receives, returns and raises."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ..errors import TurulError

TIMEOUT = 600.0
PROBLEMS = {
    "refusal": "the model declined to answer",
    "max_tokens": "the model's answer was cut off at max_output_tokens",
    "model_context_window_exceeded": "the request did not fit the model's context window",
}


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    ai_credits: float | None = None


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    usage: Usage
    # Set when a model answered but the answer is not usable.
    problem: str | None = None


class ModelError(TurulError):
    """A model call without a usable answer. It may have been billed."""

    code = "model_failed"
    status = 502


class Malformed(ModelError):
    """The model answered, but not in the form it was asked for."""

    def __init__(self) -> None:
        super().__init__("the model's answer did not follow the contract")


class Rejected(ModelError):
    """The model service refused the request before doing any work."""

    def __init__(self, message: str, *, temporary: bool, wait: float | None = None):
        super().__init__(message)
        self.temporary = temporary
        self.wait = wait


class ModelAdapter(Protocol):
    sdk: str
    model: str

    def complete(self, system: str, payload: str, schema: type[Any]) -> Completion: ...

    def close(self) -> None: ...


def rejection(status: int, retry_after: str | None = None) -> ModelError:
    """Describe a refused request without repeating anything the service said."""
    try:
        wait = max(0.0, float(retry_after)) if retry_after else None
    except ValueError:
        wait = None
    if status in (429, 503, 529):
        return Rejected("the model service is busy", temporary=True, wait=wait)
    if status in (401, 403):
        return Rejected("the model service did not accept the credential", temporary=False)
    if 300 <= status < 500:
        return Rejected("the model service rejected the request", temporary=False)
    # A gateway error can hide a request that did run.
    return ModelError("the model service failed")

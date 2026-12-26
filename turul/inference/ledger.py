"""Records what each model call used. It observes answers and never changes them."""

from __future__ import annotations

import logging
import uuid
from typing import Any
from uuid import UUID

from ..storage import Database
from ..workspace import ModelFile, Pricing
from .types import ModelAdapter, Usage

log = logging.getLogger("turul.ledger")


def estimate(pricing: Pricing | None, usage: Usage) -> float | None:
    """USD from the operator's own price list, or None when any part is not known."""
    if pricing is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    total = 0.0
    for tokens, price in (
        (usage.input_tokens, pricing.input),
        (usage.output_tokens, pricing.output),
        (usage.cache_read_tokens, pricing.cache_read),
        (usage.cache_write_tokens, pricing.cache_write),
    ):
        if tokens and price is None:
            return None
        total += (tokens or 0) * (price or 0) / 1_000_000
    return round(total, 6)


class Entry:
    def __init__(self, ledger: Ledger, name: str):
        self._ledger = ledger
        self._name = name
        self.id = uuid.uuid4()

    def finish(self, status: str, usage: Usage | None) -> None:
        self._ledger.finish(self.id, self._name, status, usage)


class Ledger:
    def __init__(
        self, database: Database | None, owner: str, question: UUID, models: dict[str, ModelFile]
    ):
        self._database = database
        self._owner = owner
        self._question = question
        self._models = models
        # False once anything about the usage of this question could not be recorded.
        self.complete = True

    def start(self, phase: str, name: str, adapter: ModelAdapter) -> Entry:
        entry = Entry(self, name)
        self._observe(
            "start_call", entry.id, self._owner, self._question, phase, adapter.sdk, adapter.model
        )
        return entry

    def finish(self, call: UUID, name: str, status: str, usage: Usage | None) -> None:
        if usage is None or (status == "completed" and usage.input_tokens is None):
            self.complete = False
        values: dict[str, Any] = {}
        if usage:
            values = {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read_tokens": usage.cache_read_tokens,
                "cache_write_tokens": usage.cache_write_tokens,
                "ai_credits": usage.ai_credits,
                "estimated_usd": estimate(self._models[name].pricing, usage),
            }
        self._observe("finish_call", call, status, values)

    def _observe(self, method: str, *arguments: Any) -> None:
        if self._database is None:
            return
        try:
            getattr(self._database, method)(*arguments)
        except Exception as error:
            self.complete = False
            log.warning("usage was not recorded", extra={"kind": type(error).__name__})

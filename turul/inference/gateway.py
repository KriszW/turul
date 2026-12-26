"""Sends what passed the privacy boundary to a model and checks what comes back."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from ..errors import PrivacyViolation
from ..privacy import Payload
from .ledger import Ledger
from .types import Completion, Malformed, ModelAdapter, ModelError, Rejected, Usage

ATTEMPTS = 3
LONGEST_WAIT = 30.0


class Gateway:
    def __init__(
        self,
        models: dict[str, ModelAdapter],
        ledger: Ledger,
        permit: Callable[[], None],
        sleep: Callable[[float], None] = time.sleep,
    ):
        """``permit`` raises if the job may not continue. It runs before every request."""
        self._models = models
        self._ledger = ledger
        self._permit = permit
        self._sleep = sleep

    def step[M: BaseModel](
        self, name: str, phase: str, system: str, payload: Payload, schema: type[M]
    ) -> M:
        """One request and its answer. ``system`` is a fixed text of Turul itself."""
        if type(payload) is not Payload:
            raise PrivacyViolation("a model payload was not produced by the privacy boundary")
        completion = self._send(name, phase, system, payload.text, schema)
        if completion.problem:
            raise ModelError(completion.problem)
        try:
            return schema.model_validate_json(completion.text)
        except ValidationError:
            raise Malformed from None

    def _send(self, name: str, phase: str, system: str, text: str, schema: type[Any]) -> Completion:
        adapter = self._models[name]
        attempt = 1
        while True:
            self._permit()
            entry = self._ledger.start(phase, name, adapter)
            try:
                completion = adapter.complete(system, text, schema)
            except Rejected as error:
                entry.finish("failed", Usage())
                if not error.temporary or attempt == ATTEMPTS:
                    raise
                self._sleep(min(error.wait or 2.0**attempt, LONGEST_WAIT))
                attempt += 1
            except BaseException:
                # Never sent again: the request may have run and been billed.
                entry.finish("unknown", None)
                raise
            else:
                entry.finish("completed", completion.usage)
                return completion

"""Sends what passed the privacy boundary to a model and checks what comes back."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from ..errors import PrivacyViolation
from ..privacy import Payload, ReviewAnswer, Sealed, VerifyAnswer
from .ledger import Ledger
from .prompts import instructions
from .types import Completion, ModelAdapter, ModelError, Rejected, Usage

ATTEMPTS = 3
LONGEST_WAIT = 30.0


@dataclass(frozen=True, slots=True)
class Answer:
    value: ReviewAnswer | VerifyAnswer
    # Items that cited something the model was never shown.
    discarded: int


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

    def ask(self, name: str, sealed: Sealed) -> Answer:
        if type(sealed) is not Sealed:
            raise PrivacyViolation("a model payload was not produced by the privacy boundary")
        dossier = sealed.dossier
        schema = ReviewAnswer if dossier.stage == "review" else VerifyAnswer
        system = instructions(dossier.stage, dossier.focus)
        phase = f"{dossier.stage}:{dossier.focus}"
        return _known(self._answer(name, phase, system, sealed.text, schema), sealed)

    def step[M: BaseModel](
        self, name: str, phase: str, system: str, payload: Payload, schema: type[M]
    ) -> M:
        """One request and its answer. ``system`` is a fixed text of Turul itself."""
        if type(payload) is not Payload:
            raise PrivacyViolation("a model payload was not produced by the privacy boundary")
        return self._answer(name, phase, system, payload.text, schema)

    def _answer[M: BaseModel](
        self, name: str, phase: str, system: str, text: str, schema: type[M]
    ) -> M:
        completion = self._send(name, phase, system, text, schema)
        if completion.problem:
            raise ModelError(completion.problem)
        try:
            return schema.model_validate_json(completion.text)
        except ValidationError:
            raise ModelError("the model's answer did not follow the contract") from None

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


def _known(value: ReviewAnswer | VerifyAnswer, sealed: Sealed) -> Answer:
    """Keep only items that refer to things in this dossier, and each at most once."""
    dossier = sealed.dossier
    facts = {fact.id for fact in dossier.facts}
    candidates = {item.id for item in dossier.candidates}
    items = candidates | {item.id for item in dossier.hypotheses}
    seen: set[str] = set()

    def fresh(alias: str, known: set[str], cited: list[str]) -> bool:
        good = alias in known and alias not in seen and set(cited) <= facts
        if good:
            seen.add(alias)
        return good

    if isinstance(value, ReviewAnswer):
        assessments = [
            item for item in value.assessments if fresh(item.candidate, candidates, item.facts)
        ]
        hypotheses = [item for item in value.hypotheses if item.facts and set(item.facts) <= facts]
        dropped = len(value.assessments) + len(value.hypotheses)
        dropped -= len(assessments) + len(hypotheses)
        return Answer(ReviewAnswer(assessments=assessments, hypotheses=hypotheses), dropped)
    checks = [item for item in value.checks if fresh(item.item, items, item.counter_facts)]
    return Answer(VerifyAnswer(checks=checks), len(value.checks) - len(checks))

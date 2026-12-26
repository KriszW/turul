"""What is kept with an answer until it expires, and how it is read again."""

from __future__ import annotations

import zlib
from collections.abc import Mapping

from ..contracts import Answer, Question, Shown
from ..errors import Conflict
from ..storage import Artifacts, Database
from .engine import Outcome
from .recall import Turn


def artifacts(
    outcome: Outcome, described: Mapping[str, str], marks: Mapping[str, list[str]]
) -> dict[str, list[dict]]:
    """``described`` has the binding of every provider whose tables a model was told about."""
    return {
        "shown": [item.model_dump(mode="json") for item in outcome.shown],
        "sent": [
            {"text": zlib.compress(text.encode()), "described": {**described}}
            for text in outcome.sent
        ],
        "marks": [{"token": token, "marks": found} for token, found in marks.items()],
    }


def turn(database: Database, store: Artifacts, owner: str, question: Question) -> Turn:
    """A finished question with everything that is kept with it."""
    answer: Answer | None = question.answer
    if answer is None:
        raise Conflict("this question has no result to look at", "no_result")
    artifact = database.artifact(owner, question.id, "question")
    shown, _ = store.read(owner, artifact, "shown")
    marks, _ = store.read(owner, artifact, "marks")
    return Turn(
        question.request.question,
        answer,
        [Shown.model_validate(item) for item in shown],
        {item["token"]: item["marks"] for item in marks},
    )


__all__ = ["artifacts", "turn"]

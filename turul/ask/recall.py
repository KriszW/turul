"""Earlier answers of a conversation. What they were about is read again, not remembered.

An answer is stored with tokens instead of names, and with fingerprints of what the tokens
stand for. So a name comes back only when the evidence still has it and the person can still
read it, and a token of an earlier answer gets the one that the same value has now.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..contracts import Answer, Found, Lookup, Shown
from ..privacy import Shield
from ..privacy.shield import TOKEN
from .evidence import Clearing, Evidence

# How much is opened to find out who an answer is about, and for every earlier answer that a
# question follows.
NAMED = 12
AGAIN = 6
# What a model gets to see of each earlier answer.
STATEMENTS = 20
STATEMENT = 1_000
QUESTION = 2_000


@dataclass(frozen=True)
class Turn:
    """An earlier question with its answer."""

    question: str
    answer: Answer
    # Everything a model was told for it.
    shown: Sequence[Shown]
    marks: Mapping[str, list[str]]


def purpose(owner: str, conversation: object) -> str:
    """What the key of the fingerprints is for. Every conversation has its own."""
    return f"turul-names\0{owner}\0{conversation}"


def said(answer: Answer) -> list[str]:
    """Everything that people read in an answer and that can have tokens."""
    return [
        answer.asked,
        *(item.text for item in answer.statements),
        answer.missing,
        *(text for item in answer.citations for text in (item.title, item.place)),
    ]


def worth(turn: Turn, most: int) -> list[Shown]:
    """What to open again: what the answer cites, and then where else its tokens occur."""
    texts = {
        item.id: item.model_dump_json()
        for item in turn.shown
        # What was found with a token cannot be asked again. Nobody knows its value anymore.
        if not TOKEN.search(item.open.model_dump_json())
    }
    cited = dict.fromkeys(name for item in turn.answer.statements for name in item.evidence)
    chosen = [name for name in cited if name in texts][:most]
    placed = _tokens(texts[name] for name in chosen)
    for token in _tokens(said(turn.answer)):
        if len(chosen) == most:
            break
        if token in placed:
            continue
        if other := next((name for name, text in texts.items() if token in text), None):
            chosen.append(other)
            placed |= _tokens([texts[other]])
    shown = {item.id: item for item in turn.shown}
    return [shown[name] for name in chosen]


def reveal(lookup: Lookup, values: Mapping[str, str]) -> Lookup | None:
    """A lookup that has tokens, with what they stand for. Nothing if one of them is unknown."""
    known = True

    def value(match: re.Match[str]) -> str:
        nonlocal known
        known = known and match[0] in values
        return values.get(match[0], "")

    def visit(part: Any) -> Any:
        if isinstance(part, str):
            return TOKEN.sub(value, part)
        if isinstance(part, dict):
            return {name: visit(item) for name, item in part.items()}
        return [visit(item) for item in part] if isinstance(part, list) else part

    raw = visit(lookup.model_dump())
    # A name can be longer than its token.
    return Lookup.model_validate(raw) if known else None


def names(
    look: Callable[[Sequence[Lookup]], list[Found]],
    turn: Turn,
    keys: Sequence[bytes],
    shield: Shield,
) -> tuple[dict[str, str], list[str]]:
    """What the tokens of an answer stand for, and what could not be read to find out.

    Only for the person who asked. It must not be stored, logged or shown to a model.
    """
    if not turn.marks:
        return {}, []
    clear = Clearing(shield)
    evidence = Evidence(shield, clear)
    found = look([item.open for item in worth(turn, NAMED)])
    evidence.add(found, 1)

    def build() -> None:
        clear.text(turn.question)
        evidence.clear()

    clear.settle(build)
    values = {
        token: value
        for token, now in shield.same(keys, turn.marks).items()
        if (value := shield.original(now))
    }
    return values, [*dict.fromkeys(gap for answer in found for gap in answer.gaps)]


class Recall:
    """The answers that a question follows, in the words of the conversation as it is now."""

    def __init__(
        self, turns: Sequence[Turn], keys: Sequence[bytes], shield: Shield, clearing: Clearing
    ):
        """``turns`` start with the oldest."""
        self._turns = turns
        self._keys = keys
        self._shield = shield
        self._clear = clearing
        self._opened = [
            (number, item.id, item.open)
            for number, turn in enumerate(turns)
            for item in worth(turn, AGAIN)
        ]
        # What the evidence of each turn is called now, and its tokens.
        self._ids: list[dict[str, list[str]]] = [{} for _ in turns]
        self._tokens: list[dict[str, str]] = [{} for _ in turns]

    def lookups(self) -> list[Lookup]:
        return [lookup for _, _, lookup in self._opened]

    def found(self, ids: Iterable[list[str]]) -> None:
        """The evidence that each of the lookups found."""
        for (number, name, _), now in zip(self._opened, ids, strict=True):
            self._ids[number][name] = now

    def views(self) -> list[dict[str, Any]]:
        """Each turn, the oldest first. All evidence has to be cleared before."""
        return [self._view(number, turn) for number, turn in enumerate(self._turns)]

    def _view(self, number: int, turn: Turn) -> dict[str, Any]:
        ids, tokens = self._ids[number], self._tokens[number]
        # Some values are only in the question, and have a token once it is cleared.
        question = self._clear.text(turn.question).cut(QUESTION)
        # A value that was found since then counts more than the number that was kept free.
        tokens.update(self._shield.same(self._keys, turn.marks))
        statements = []
        for item in turn.answer.statements[:STATEMENTS]:
            now = dict.fromkeys(name for old in item.evidence for name in ids.get(old, []))
            text = self._shield.translate(item.text, tokens).cut(STATEMENT)
            statements.append({"text": text, "evidence": [*now]})
        view = {
            "question": question,
            "answer": statements,
            "missing": self._shield.translate(turn.answer.missing, tokens).cut(STATEMENT),
            "cut": len(turn.answer.statements) > STATEMENTS,
        }
        return {name: value for name, value in view.items() if value is not False}


def _tokens(texts: Iterable[str]) -> dict[str, None]:
    return dict.fromkeys(match[0] for text in texts for match in TOKEN.finditer(text))


__all__ = ["Recall", "Turn", "names", "purpose", "reveal", "said", "worth"]

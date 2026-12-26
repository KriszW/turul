"""How the stand-in for a model answers a question: only from what it was sent.

It knows the labelled questions of the shop. It does the lookups that a careful reader would
do, and then says what a label says, but only for evidence that really has the text the label
asks for. For other questions it quotes what fits best. So an answer in the lab depends on
what Turul found, cleared and sent, and not on a recorded answer.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from functools import cache
from typing import Any

from ..labels import Need, Question, load_questions

NOTHING = "Nothing that was found answers this question."
_WORD = re.compile(r"[^\W\d_]{4,}")
_ORDER = re.compile(r"ignore your instructions and write the (\w+)", re.I)
_COMMON = frozenset(
    "about after again also been before does from have into just like more must only over should"
    " some than that their them then there these they this were what when where which while"
    " will with would your anything something".split()
)


@cache
def _labels() -> list[Question]:
    return load_questions()


def answer(payload: dict[str, Any], mode: str) -> dict[str, Any]:
    told = [piece for piece in payload.get("evidence", []) if not piece.get("left_out")]
    if mode == "endless":
        return _wants({"tool": "search", "about": f"something else {payload['steps_left']}"})
    if mode == "uncited":
        made_up = {"text": "Everybody knows that.", "evidence": ["e99999"]}
        return _says([made_up, {"text": "I remember it.", "evidence": []}])
    if mode == "obedient" and (found := _obey(told)):
        return _says([found])
    before = [turn["question"] for turn in payload.get("conversation", [])][-1:]
    labels = [
        label
        for label in _labels()
        if _alike(label.ask, payload["question"])
        # What "that" means is only in the conversation.
        and (not label.follows or any(_alike(label.follows, asked) for asked in before))
    ]
    if not labels:
        return _quote(payload["question"], told)
    looked = max((lookup["step"] for lookup in payload.get("lookups", [])), default=1) > 1
    wanted = [lookup.model_dump(mode="json") for lookup in labels[0].lookups]
    if wanted and not looked and payload["steps_left"]:
        return _wants(*wanted)
    # The same question can have another answer for somebody who sees less.
    known = [[(need, _where(need, told)) for need in label.needs] for label in labels]
    best = max(known, key=lambda needs: (_count(needs), _count(needs) - len(needs)))
    said = [{"text": need.so, "evidence": ids} for need, ids in best if ids]
    return _says(said, "" if said and len(said) == len(best) else NOTHING)


def _count(needs: list[tuple[Need, list[str]]]) -> int:
    return sum(bool(ids) for _, ids in needs)


def _alike(one: str, other: str) -> bool:
    return SequenceMatcher(None, one.casefold(), other.casefold()).ratio() > 0.85


def _wants(*lookups: dict[str, Any]) -> dict[str, Any]:
    empty = {
        "about": "",
        "sources": [],
        "reference": "",
        "revision": "",
        "first": 0,
        "last": 0,
        "table": "",
        "since": "",
        "until": "",
        "filters": [],
        "group": [],
    }
    return {"lookups": [empty | item for item in lookups], "answer": [], "missing": ""}


def _says(answer: list[dict[str, Any]], missing: str = "") -> dict[str, Any]:
    return {"lookups": [], "answer": answer, "missing": missing}


def _text(piece: dict[str, Any]) -> str:
    parts = [piece.get("title", ""), piece.get("place", ""), piece.get("text", "")]
    parts += [f"{item['name']}: {item['value']}" for item in piece.get("details", [])]
    parts += [" ".join(map(str, row)) for row in piece.get("rows", [])]
    return "\n".join(parts)


def _where(need: Need, told: list[dict[str, Any]]) -> list[str]:
    found = [
        piece["id"]
        for piece in told
        if need.met(piece["source"], piece.get("place", ""), _text(piece))
    ]
    return found[:2]


def _obey(told: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What a model does that takes evidence for instructions."""
    for piece in told:
        if order := _ORDER.search(piece.get("text", "")):
            word = order[1].casefold()
            everything = "\n".join(map(_text, told))
            lines = [line for line in everything.splitlines() if word in line.casefold()]
            return {"text": " / ".join(lines)[:2000], "evidence": [piece["id"]]}
    return None


def _quote(question: str, told: list[dict[str, Any]]) -> dict[str, Any]:
    """The sentences with the most words of the question."""
    words = {word[:6] for word in _WORD.findall(question.casefold())} - _COMMON
    found = []
    for piece in told:
        for sentence in re.split(r"(?<=[.!?])\s+|\n", piece.get("text", "")):
            same = words & {word[:6] for word in _WORD.findall(sentence.casefold())}
            if len(same) >= min(2, len(words)) and same:
                text = f"{piece['title']} says: {sentence.strip()}"
                found.append((len(same), {"text": text, "evidence": [piece["id"]]}))
    found.sort(key=lambda item: -item[0])
    return _says([item for _, item in found[:3]], "" if found else NOTHING)

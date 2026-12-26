"""The labelled questions and tasks of the synthetic shop, with the evidence that they need."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from turul.contracts import Lookup

QUESTIONS = Path(__file__).with_name("questions.yaml")
TASKS = Path(__file__).with_name("tasks.yaml")


@dataclass
class Need:
    places: list[str]
    says: str
    so: str

    def met(self, source: str, place: str, text: str) -> bool:
        """Whether something that was shown from there says this."""
        where = f"{source} {place}"
        return any(map(where.startswith, self.places)) and self.says in " ".join(text.split())


@dataclass
class Question:
    ask: str
    profile: str = "company"
    who: str = "alice"
    # The question of the same person that it was asked after.
    follows: str = ""
    needs: list[Need] = field(default_factory=list)
    lookups: list[Lookup] = field(default_factory=list)
    never: list[str] = field(default_factory=list)
    # Only for tasks: how many characters their context may have.
    most: int = 16_000


def load_questions(path: Path = QUESTIONS) -> list[Question]:
    found: list[Question] = []
    for item in yaml.safe_load(path.read_text("utf-8")):
        needs = [
            Need([need["in"]] if isinstance(need["in"], str) else need["in"], need["says"], so)
            for need in item.pop("needs", [])
            if (so := need["so"])
        ]
        lookups = [Lookup.model_validate(lookup) for lookup in item.pop("lookups", [])]
        question = Question(needs=needs, lookups=lookups, **item)
        if question.follows and (question.who, question.follows) not in {
            (earlier.who, earlier.ask) for earlier in found
        }:
            raise ValueError(f"'{question.ask}' follows a question that is not above it")
        found.append(question)
    return found

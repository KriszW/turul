"""Ask labelled questions and measure which of the needed evidence is found.

    python -m lab.questions
    python -m lab.questions --postgres postgresql://localhost/postgres --json

No model takes part. This measures what a model would get to see: at first, and after the
lookups that a careful reader would make. For a question that follows another one, what the
earlier answer rests on is opened again first. Everything runs against the synthetic shop, in a
database that is created for the run and dropped afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg

from turul.ask.desk import Desk, opening
from turul.ask.recall import AGAIN
from turul.contracts import Found, Item, Lookup
from turul.storage import Database, Files, migrate

from .labels import QUESTIONS, Need, Question, load_questions
from .simulator import Simulator
from .world import BASE, World


@dataclass
class Score:
    ask: str
    who: str
    answerable: bool
    # Needed facts by when they were found.
    first: list[str] = field(default_factory=list)
    later: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    # What this person may not see, but got.
    leaked: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    # Characters of evidence at first, because a model has to read all of it.
    size: int = 0


def shown(item: Item) -> str:
    """All the text of an item."""
    parts = [item.title, item.place, item.text]
    parts += [f"{name}: {value}" for name, value in item.details.items()]
    parts += [" ".join(map(str, row)) for row in item.rows]
    return "\n".join(parts)


def _met(need: Need, item: Item) -> bool:
    return need.met(item.source, item.place, shown(item))


def score(question: Question, first: list[Found], later: list[Found]) -> Score:
    result = Score(question.ask, question.who, bool(question.needs))
    early = [item for found in first for item in found.items]
    late = [item for found in later for item in found.items]
    for need in question.needs:
        if any(_met(need, item) for item in early):
            result.first.append(need.so)
        elif any(_met(need, item) for item in late):
            result.later.append(need.so)
        else:
            result.missed.append(need.so)
    everything = "\n".join(map(shown, [*early, *late]))
    result.leaked = [text for text in question.never if text in everything]
    result.gaps = [*dict.fromkeys(gap for found in [*first, *later] for gap in found.gaps)]
    result.size = sum(len(shown(item)) for item in early)
    return result


def measure(questions: Iterable[Question], desk_for: Callable[[str, str], Desk]) -> list[Score]:
    """``desk_for`` gives the desk of a person in a profile."""
    desks: dict[tuple[str, str], Desk] = {}
    # What a good answer to each question cites.
    cited: dict[tuple[str, str], list[Lookup]] = {}
    scores = []
    for question in questions:
        key = (question.who, question.profile)
        desk = desks.get(key) or desks.setdefault(key, desk_for(*key))
        again = cited[question.who, question.follows] if question.follows else []
        first = desk.run([*again[:AGAIN], *opening(question.ask)])
        later = desk.run(question.lookups)
        scores.append(score(question, first, later))
        cited[question.who, question.ask] = [
            item.open
            for found in [*first, *later]
            for item in found.items
            if any(_met(need, item) for need in question.needs)
        ]
    return scores


def totals(scores: list[Score]) -> dict[str, Any]:
    answerable = [item for item in scores if item.answerable]
    first, later, missed = (
        sum(len(getattr(item, name)) for item in scores) for name in ("first", "later", "missed")
    )
    return {
        "questions": len(scores),
        "unanswerable": len(scores) - len(answerable),
        "needed": first + later + missed,
        "found_first": first,
        "found_later": later,
        "missed": missed,
        "complete_at_first": sum(not item.later and not item.missed for item in answerable),
        "leaked": sum(len(item.leaked) for item in scores),
        "characters_at_first": sum(item.size for item in scores) // max(1, len(scores)),
    }


@contextmanager
def shop(postgres: str, people: Iterable[str]) -> Iterator[Callable[[str, str], Desk]]:
    """The desks of these people, in a new database that is dropped at the end."""
    name = f"turul_questions_{uuid4().hex[:12]}"
    url = psycopg.conninfo.make_conninfo(postgres, dbname=name)
    with psycopg.connect(postgres, autocommit=True) as connection:
        connection.execute(f'create database "{name}"')
    try:
        migrate(url)
        database = Database(url).open()
        try:
            with tempfile.TemporaryDirectory() as folder:
                world = World(Simulator(BASE), Path(folder), database)
                world.grant(*people)

                def desk_for(person: str, profile: str) -> Desk:
                    session = world.gate.session(world.link(person).owner, world.context)
                    return Desk(session, world.context, profile, Files(database), for_models=True)

                yield desk_for
        finally:
            database.close()
    finally:
        with psycopg.connect(postgres, autocommit=True) as connection:
            connection.execute(f'drop database "{name}" with (force)')


def in_the_shop(postgres: str, questions: list[Question]) -> list[Score]:
    with shop(postgres, {question.who for question in questions}) as desk_for:
        return measure(questions, desk_for)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab.questions", description=__doc__.split("\n", 1)[0])
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument(
        "--postgres",
        default=os.environ.get("TURUL_TEST_POSTGRES"),
        help="a server where a database may be created, TURUL_TEST_POSTGRES by default",
    )
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(arguments)
    if not options.postgres:
        parser.error("--postgres is needed")
    scores = in_the_shop(options.postgres, load_questions(options.questions))
    summary = totals(scores)
    if options.json:
        print(json.dumps({"totals": summary, "questions": [asdict(s) for s in scores]}, indent=2))
    else:
        for item in scores:
            good = not item.missed and not item.leaked
            print(f"{'ok  ' if good else 'FAIL'} {item.ask}")
            for word in ("later", "missed", "leaked", "gaps"):
                for label in getattr(item, word):
                    print(f"       {word}: {label}")
        print("\n" + ", ".join(f"{name}: {value}" for name, value in summary.items()))
    return 1 if summary["missed"] or summary["leaked"] else 0


if __name__ == "__main__":
    sys.exit(main())

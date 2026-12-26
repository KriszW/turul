"""Prepare the context for labelled tasks and measure whether it has what is needed.

    python -m lab.tasks
    python -m lab.tasks --postgres postgresql://localhost/postgres --json

This measures what a coding agent gets before it starts: after the tokenizer, and only as much
as the task has room for. Evidence of which only the title is in there does not count.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from turul.ask.agents import Agents
from turul.ask.desk import Desk
from turul.contracts import ContextRequest, Told
from turul.workspace import load_context

from .labels import TASKS, Need, Question, load_questions
from .questions import shop
from .simulator.company import CANARIES
from .world import CONTEXT


@dataclass
class Score:
    ask: str
    who: str
    # Needed facts, by whether they are in the context.
    there: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    # What this person may not see, and what no agent may see.
    leaked: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    # How many things are in there, how many were found, and the characters of the whole.
    shown: int = 0
    found: int = 0
    size: int = 0


class _Here:
    """Does everything at once, at desks that stay open."""

    def __init__(self, desk_for: Callable[[str, str], Desk]):
        self._desk_for = desk_for
        self._desks: dict[tuple[str, str], Desk] = {}

    def run(self, owner: str, profile: str, key: Any, work: Callable, for_models: bool) -> Any:
        assert for_models
        desk = self._desks.get((owner, profile)) or self._desk_for(owner, profile)
        self._desks[owner, profile] = desk
        return work(desk)


def _met(need: Need, item: Told) -> bool:
    parts = [item.title, item.text, *(f"{one.name}: {one.value}" for one in item.details)]
    return need.met(item.source, item.place, "\n".join(parts))


def measure(tasks: list[Question], agents: Agents) -> list[Score]:
    scores = []
    for task in tasks:
        request = ContextRequest(
            profile=task.profile, session=uuid4(), task=task.ask, most=task.most
        )
        handed = agents.context(task.who, request)
        text = handed.model_dump_json()
        score = Score(task.ask, task.who, gaps=handed.gaps, shown=len(handed.evidence))
        for need in task.needs:
            there = any(_met(need, item) for item in handed.evidence)
            (score.there if there else score.missed).append(need.so)
        score.leaked = [value for value in (*task.never, *CANARIES.values()) if value in text]
        score.found = score.shown + len(handed.left_out) + handed.omitted
        score.size = sum(len(item.model_dump_json()) for item in handed.evidence)
        scores.append(score)
    return scores


def in_the_shop(postgres: str, tasks: list[Question]) -> list[Score]:
    context = load_context(CONTEXT, lambda url: url, production=True)
    with shop(postgres, {task.who for task in tasks}) as desk_for:
        agents = Agents(_Here(desk_for), context.names, context.providers)
        return measure(tasks, agents)


def totals(scores: list[Score]) -> dict[str, int]:
    return {
        "tasks": len(scores),
        "needed": sum(len(item.there) + len(item.missed) for item in scores),
        "missed": sum(len(item.missed) for item in scores),
        "leaked": sum(len(item.leaked) for item in scores),
        "characters": sum(item.size for item in scores) // max(1, len(scores)),
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab.tasks", description=__doc__.split("\n", 1)[0])
    parser.add_argument("--tasks", type=Path, default=TASKS)
    parser.add_argument(
        "--postgres",
        default=os.environ.get("TURUL_TEST_POSTGRES"),
        help="a server where a database may be created, TURUL_TEST_POSTGRES by default",
    )
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(arguments)
    if not options.postgres:
        parser.error("--postgres is needed")
    scores = in_the_shop(options.postgres, load_questions(options.tasks))
    summary = totals(scores)
    if options.json:
        print(json.dumps({"totals": summary, "tasks": [asdict(s) for s in scores]}, indent=2))
    else:
        for item in scores:
            good = not item.missed and not item.leaked
            print(f"{'ok  ' if good else 'FAIL'} {item.ask} ({item.shown} of {item.found})")
            for word in ("missed", "leaked", "gaps"):
                for label in getattr(item, word):
                    print(f"       {word}: {label}")
        print("\n" + ", ".join(f"{name}: {value}" for name, value in summary.items()))
    return 1 if summary["missed"] or summary["leaked"] else 0


if __name__ == "__main__":
    sys.exit(main())

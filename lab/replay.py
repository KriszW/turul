"""Replay labelled changes and measure what a review finds, misses and makes up.

    python -m lab.replay
    python -m lab.replay --context lab/.state/context --reviewers primary --verifier second

Without models only the rules are measured. With models the same cases show whether a
model, or a second one, adds anything. Every input is pinned in the fixtures, so nothing
that was learned later can leak into a run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

from turul.contracts import Fact, Finding
from turul.intelligence.analyze import Analyzer, Snapshot
from turul.intelligence.rules import RULES, Comparison
from turul.review.engine import Engine
from turul.review.wording import CONCERNS

from .simulator.repositories import load_shop

CASES = Path(__file__).with_name("replay.yaml")


@dataclass
class Case:
    name: str
    change: dict[str, int] = field(default_factory=dict)
    edits: dict[str, dict[str, list[list[str]]]] = field(default_factory=dict)
    workload: dict[str, list[str]] = field(default_factory=dict)
    expect: list[str] = field(default_factory=list)
    may: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if bool(self.change) == bool(self.edits):
            raise ValueError(f"{self.name}: give either a change or edits")
        for label in [*self.expect, *self.may]:
            if label.split(" ", 1)[0] not in {*RULES, *CONCERNS}:
                raise ValueError(f"{self.name}: unknown rule in '{label}'")

    @property
    def clean(self) -> bool:
        return not self.expect and not self.may

    def comparison(self) -> Comparison:
        shop, analyzer, pairs = load_shop(), Analyzer(), {}
        first = next(iter(self.change or self.edits))
        for name in [first, *(name for name in shop if name != first)]:
            repository = shop[name]
            main = repository.branches["main"]
            before = after = repository.commits[main]
            head = main
            if name in self.change:
                head = repository.changes[self.change[name]].head
                after = repository.commits[head]
            elif name in self.edits:
                after, head = self._edited(name, before), "edited"
            found = analyzer.pair(name, Snapshot(main, before), Snapshot(head, after))
            pairs[name] = (found.base, found.head)
        return Comparison(first, pairs)

    def _edited(self, source: str, files: dict[str, bytes]) -> dict[str, bytes]:
        files = dict(files)
        for path, pairs in self.edits[source].items():
            # Fixtures may be checked out with either line ending.
            text = files[path].decode().replace("\r\n", "\n")
            for old, new in pairs:
                if old not in text:
                    raise ValueError(f"{self.name}: '{old}' is not in {source}:{path}")
                text = text.replace(old, new)
            files[path] = text.encode()
        return files

    def facts(self) -> list[Fact]:
        return [
            Fact(
                provider="cluster",
                kind="workload",
                title=f"deployment/{source}",
                reference=f"shop/deployment/{source}",
                source=source,
                keys=keys,
                keys_complete=True,
                observed_at=datetime.now(UTC),
            )
            for source, keys in self.workload.items()
        ]


@dataclass
class Score:
    name: str
    clean: bool
    found: list[str] = field(default_factory=list)
    # Reported, but only as something to look at.
    weak: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    alarms: list[str] = field(default_factory=list)


def load_cases(path: Path = CASES) -> list[Case]:
    return [Case(**item) for item in yaml.safe_load(path.read_text("utf-8"))]


def _matches(label: str, finding: Finding) -> bool:
    rule, _, place = label.partition(" ")
    places = {f"{item.source}:{item.path}" for item in finding.evidence}
    return rule == finding.rule and (not place or place in places)


def score(case: Case, findings: list[Finding], signals: list[Finding]) -> Score:
    result = Score(case.name, case.clean)
    for label in case.expect:
        if any(_matches(label, item) for item in findings):
            result.found.append(label)
        elif any(_matches(label, item) for item in signals):
            result.weak.append(label)
        else:
            result.missed.append(label)
    for item in findings:
        if not any(_matches(label, item) for label in (*case.expect, *case.may)):
            result.alarms.append(item.rule)
    return result


def replay(cases: Iterable[Case], engine: Engine) -> list[Score]:
    scores = []
    for case in cases:
        outcome = engine.review(case.comparison(), case.facts())
        scores.append(score(case, outcome.findings, outcome.signals))
    return scores


def totals(scores: list[Score]) -> dict[str, Any]:
    found = sum(len(item.found) for item in scores)
    weak = sum(len(item.weak) for item in scores)
    missed = sum(len(item.missed) for item in scores)
    alarms = sum(len(item.alarms) for item in scores)
    return {
        "cases": len(scores),
        "clean_cases": sum(item.clean for item in scores),
        "expected": found + weak + missed,
        "found": found,
        "only_signalled": weak,
        "missed": missed,
        "false_alarms": alarms,
        "clean_cases_with_alarms": sum(bool(item.alarms) for item in scores if item.clean),
    }


class Tally:
    """Counts tokens in memory. It is printed and decides nothing."""

    def __init__(self) -> None:
        self.used: Counter[str] = Counter()

    def start_call(self, *_: object) -> None:
        self.used["calls"] += 1

    def finish_call(self, call: object, status: str, usage: dict[str, Any]) -> None:
        self.used[status] += 1
        self.used.update({name: value for name, value in usage.items() if value})


def with_models(folder: Path, reviewers: list[str], verifier: str | None) -> tuple[Engine, Tally]:
    """An engine that uses the operator's own model configuration and keys."""
    from turul.inference import Gateway, Ledger, open_model
    from turul.settings import Settings
    from turul.workspace import load_context

    unused = {
        "TURUL_POSTGRES": "postgresql://unused",
        "TURUL_MONGO": "mongodb://unused",
        "TURUL_GRANTS": "unused",
    }
    settings = Settings.from_env(unused | dict(os.environ) | {"TURUL_CONTEXT": str(folder)})
    context = load_context(folder, settings.check_origin, settings.production)
    names = list(dict.fromkeys([*reviewers, *([verifier] if verifier else [])]))
    models = {name: open_model(settings, name, context.models[name]) for name in names}
    tally = Tally()
    ledger = Ledger(tally, "replay", uuid4(), context.models)  # type: ignore[arg-type]
    return Engine(Gateway(models, ledger, lambda: None), reviewers, verifier), tally


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab.replay", description=__doc__.split("\n", 1)[0])
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--context", type=Path, help="context directory that defines the models")
    parser.add_argument("--reviewers", default="", help="comma-separated model names")
    parser.add_argument("--verifier")
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(arguments)
    reviewers = [name for name in options.reviewers.split(",") if name]
    tally = None
    if reviewers or options.verifier:
        if not options.context:
            parser.error("--context is needed to use models")
        engine, tally = with_models(options.context, reviewers, options.verifier)
    else:
        engine = Engine(None, [], None)
    scores = replay(load_cases(options.cases), engine)
    summary = totals(scores)
    if options.json:
        body = {"totals": summary, "cases": [asdict(item) for item in scores]}
        if tally:
            body["usage"] = dict(tally.used)
        print(json.dumps(body, indent=2))
    else:
        for item in scores:
            good = not item.missed and not item.alarms
            print(f"{'ok  ' if good else 'FAIL'} {item.name}")
            for word in ("weak", "missed", "alarms"):
                for label in getattr(item, word):
                    print(f"       {word}: {label}")
        print("\n" + ", ".join(f"{name}: {value}" for name, value in summary.items()))
        if tally:
            print(", ".join(f"{name}: {value}" for name, value in tally.used.items()))
    return 1 if summary["missed"] or summary["false_alarms"] else 0


if __name__ == "__main__":
    sys.exit(main())

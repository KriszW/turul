"""Replay labelled changes and measure what the impact check finds, misses and makes up.

    python -m lab.replay

No model takes part. Every input is pinned in the fixtures, so nothing that was learned
later can leak into a run.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from turul.contracts import Fact
from turul.intelligence.analyze import Analyzer, Snapshot
from turul.intelligence.rules import RULES, Candidate, Comparison

from .simulator.repositories import load_shop

CASES = Path(__file__).with_name("replay.yaml")


@dataclass
class Case:
    name: str
    change: dict[str, int] = field(default_factory=dict)
    edits: dict[str, dict[str, list[list[str]]]] = field(default_factory=dict)
    workload: dict[str, list[str]] = field(default_factory=dict)
    expect: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if bool(self.change) == bool(self.edits):
            raise ValueError(f"{self.name}: give either a change or edits")
        for label in self.expect:
            if label.split(" ", 1)[0] not in RULES:
                raise ValueError(f"{self.name}: unknown rule in '{label}'")

    @property
    def clean(self) -> bool:
        return not self.expect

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
    # Reported, but only as something that the change may break.
    weak: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    alarms: list[str] = field(default_factory=list)


def load_cases(path: Path = CASES) -> list[Case]:
    return [Case(**item) for item in yaml.safe_load(path.read_text("utf-8"))]


def _matches(label: str, candidate: Candidate) -> bool:
    rule, _, place = label.partition(" ")
    places = {f"{atom.source}:{atom.path}" for atom in candidate.atoms}
    return rule == candidate.rule and (not place or place in places)


def score(case: Case, candidates: list[Candidate]) -> Score:
    result = Score(case.name, case.clean)
    proven = [item for item in candidates if item.strength == "proven"]
    for label in case.expect:
        if any(_matches(label, item) for item in proven):
            result.found.append(label)
        elif any(_matches(label, item) for item in candidates):
            result.weak.append(label)
        else:
            result.missed.append(label)
    for item in proven:
        if not any(_matches(label, item) for label in case.expect):
            result.alarms.append(item.rule)
    return result


def replay(cases: Iterable[Case]) -> list[Score]:
    return [score(case, case.comparison().candidates(case.facts())) for case in cases]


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


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lab.replay", description=__doc__.split("\n", 1)[0])
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(arguments)
    scores = replay(load_cases(options.cases))
    summary = totals(scores)
    if options.json:
        body = {"totals": summary, "cases": [asdict(item) for item in scores]}
        print(json.dumps(body, indent=2))
    else:
        for item in scores:
            good = not item.missed and not item.alarms
            print(f"{'ok  ' if good else 'FAIL'} {item.name}")
            for word in ("weak", "missed", "alarms"):
                for label in getattr(item, word):
                    print(f"       {word}: {label}")
        print("\n" + ", ".join(f"{name}: {value}" for name, value in summary.items()))
    return 1 if summary["missed"] or summary["false_alarms"] else 0


if __name__ == "__main__":
    sys.exit(main())

"""Offline evaluation: consume paired snapshots and score without exposing labels to analysis."""

import argparse
import json
from pathlib import Path

from turul.config import Strict
from turul.intelligence import analyze
from turul.review import cited, score


class Case(Strict):
    before: dict[str, str]
    after: dict[str, str]
    expected: list[str]


def replay(cases):
    predicted, expected = [], []
    count = 0
    for index, case in enumerate(cases):
        count += 1
        findings = cited(analyze(case.before, case.after))
        predicted.extend(f"{index}:{f['path']}:{f['line']}:{f['rule']}" for f in findings)
        expected.extend(f"{index}:{label}" for label in case.expected)
    return {"cases": count, **score(predicted, expected)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--check", action="store_true", help="Fail on an empty suite or mismatch")
    args = parser.parse_args()
    result = replay(
        Case.model_validate_json(line)
        for line in args.suite.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    print(json.dumps(result))
    if args.check and (
        not result["cases"] or result["false_positives"] or result["missed"] or result["duplicates"]
    ):
        raise SystemExit(1)

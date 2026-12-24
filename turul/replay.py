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
    for index, case in enumerate(cases):
        findings = cited(analyze(case.before, case.after))
        predicted.extend(f"{index}:{f['path']}:{f['line']}:{f['rule']}" for f in findings)
        expected.extend(f"{index}:{label}" for label in case.expected)
    return score(predicted, expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    suite = parser.parse_args().suite
    print(
        json.dumps(
            replay(
                Case.model_validate_json(line)
                for line in suite.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        )
    )

"""Closed projection: raw text never enters an inference request, even on detector misses."""

import secrets
from typing import Literal

from pydantic import TypeAdapter

from turul.intelligence.models import ChangeKind, Rule

_rule = TypeAdapter(Rule)
_change = TypeAdapter(ChangeKind)
_severity = TypeAdapter(Literal["high", "medium"])


class Aliases:
    def __init__(self):
        self._tokens = {}

    def replace(
        self, category: Literal["file", "entity", "person", "email", "account"], value: str
    ):
        if category not in {"file", "entity", "person", "email", "account"} or not value:
            raise ValueError("Unknown or empty identifier")
        key = (category, value)
        if key not in self._tokens:
            self._tokens[key] = category + "_" + secrets.token_hex(8)
        return self._tokens[key]

    def project(self, changes, candidates):
        facts = []
        for change in changes:
            facts.append(
                {
                    "file": self.replace("file", change["path"]),
                    "change": _change.validate_python(change["kind"], strict=True),
                    "before": self.replace("entity", change["before"])
                    if change.get("before")
                    else None,
                    "after": self.replace("entity", change["after"])
                    if change.get("after")
                    else None,
                    "affected": [self.replace("entity", item) for item in change["impact"]],
                }
            )
        hypotheses = []
        for index, issue in enumerate(candidates):
            hypotheses.append(
                {
                    "index": index,
                    "file": self.replace("file", issue["path"]),
                    "rule": _rule.validate_python(issue["rule"], strict=True),
                    "severity": _severity.validate_python(issue["severity"], strict=True),
                    "evidence": [self.replace("entity", item) for item in issue["evidence"]],
                }
            )
        return {"changes": facts, "candidates": hypotheses}

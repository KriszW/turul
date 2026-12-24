"""Bounded, human-only comparison of reauthorized in-memory snapshots."""

from difflib import SequenceMatcher
from itertools import zip_longest
from typing import Literal

from turul.config import Strict


class Row(Strict):
    kind: Literal["equal", "insert", "delete", "replace"]
    base: int | None
    head: int | None
    left: str
    right: str
    findings: list[int]


class Comparison(Strict):
    files: list[str]
    selected: int | None
    rows: list[Row]
    omitted: str | None = None


def compare(before: dict, after: dict, findings: list, index: int) -> Comparison:
    files = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    if not files and index == 0:
        return Comparison(files=[], selected=None, rows=[])
    if not 0 <= index < len(files):
        raise IndexError
    path = files[index]
    view = Comparison(files=files, selected=index, rows=[])
    old, new = before.get(path, ""), after.get(path, "")
    if len(old) + len(new) > 256_000 or old.count("\n") + new.count("\n") > 2000:
        view.omitted = "File exceeds the inline comparison limit. Inspect the pinned revisions."
        return view
    left, right = old.splitlines(keepends=True), new.splitlines(keepends=True)
    notes = {}
    for i, finding in enumerate(findings):
        if finding["path"] == path:
            notes.setdefault((finding.get("side", "head"), finding["line"]), []).append(i)
    for kind, a, b, c, d in SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
        for x, y in zip_longest(range(a, b), range(c, d)):
            base = x + 1 if x is not None else None
            head = y + 1 if y is not None else None
            view.rows.append(
                Row(
                    kind=kind,
                    base=base,
                    head=head,
                    left=left[x] if x is not None else "",
                    right=right[y] if y is not None else "",
                    findings=notes.get(("base", base), []) + notes.get(("head", head), []),
                )
            )
    return view

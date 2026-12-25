"""Side-by-side comparison of two versions of a file."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from difflib import SequenceMatcher
from itertools import pairwise, zip_longest

from ..contracts import DiffRow

AROUND = 5
MAX_ROWS = 3000
MAX_LINE = 1000
# Line pairs that may be compared one by one. What is beyond that is shown as replaced.
BLOCK = 40_000
BUDGET = 1_000_000


def text_of(data: bytes) -> str | None:
    """Readable text, or None for a binary file."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return None if b"\0" in data else data.decode("utf-8-sig", "replace")


def lines_of(text: str) -> list[str]:
    """Numbered like the analyzers number them, by newline characters only."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    return lines[:-1] if not lines[-1] else lines


def _anchors(before: Sequence[str], after: Sequence[str]) -> list[tuple[int, int]]:
    """Lines that occur once on each side, as the longest run in the same order."""
    old, new = Counter(before), Counter(after)
    places = {line: at for at, line in enumerate(after) if new[line] == 1}
    pairs = [
        (at, places[line]) for at, line in enumerate(before) if old[line] == 1 and line in places
    ]
    ends: list[int] = []
    last: list[int] = []
    previous: list[int] = []
    for index, (_, at) in enumerate(pairs):
        length = bisect_left(ends, at)
        previous.append(last[length - 1] if length else -1)
        ends[length : length + 1] = [at]
        last[length : length + 1] = [index]
    found = []
    index = last[-1] if last else -1
    while index >= 0:
        found.append(pairs[index])
        index = previous[index]
    return found[::-1]


def align(before: Sequence[str], after: Sequence[str]) -> list[tuple[int, int]]:
    """Pairs of equal lines. Cost stays bounded for any input."""
    found: list[tuple[int, int]] = []
    budget = BUDGET
    work = [(0, len(before), 0, len(after), 0)]
    while work:
        a, a_end, b, b_end, depth = work.pop()
        while a < a_end and b < b_end and before[a] == after[b]:
            found.append((a, b))
            a, b = a + 1, b + 1
        while a < a_end and b < b_end and before[a_end - 1] == after[b_end - 1]:
            a_end, b_end = a_end - 1, b_end - 1
            found.append((a_end, b_end))
        if a == a_end or b == b_end:
            continue
        old, new = before[a:a_end], after[b:b_end]
        anchors = _anchors(old, new) if depth < 20 else []
        if anchors:
            found += [(a + i, b + j) for i, j in anchors]
            edges = [(-1, -1), *anchors, (len(old), len(new))]
            work += [
                (a + i + 1, a + i_end, b + j + 1, b + j_end, depth + 1)
                for (i, j), (i_end, j_end) in pairwise(edges)
            ]
        elif len(old) * len(new) <= min(BLOCK, budget):
            budget -= len(old) * len(new)
            for block in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks():
                found += [(a + block.a + n, b + block.b + n) for n in range(block.size)]
    return sorted(found)


def _numbered(before: list[str], after: list[str]) -> Iterable[tuple[str, int | None, int | None]]:
    a = b = 0
    for a_next, b_next in [*align(before, after), (len(before), len(after))]:
        for old, new in zip_longest(range(a, a_next), range(b, b_next)):
            kind = "added" if old is None else "removed" if new is None else "changed"
            yield kind, old, new
        if a_next < len(before) and b_next < len(after):
            yield "same", a_next, b_next
        a, b = a_next + 1, b_next + 1


def side_by_side(
    before: str, after: str, marks: Mapping[tuple[str, int], Sequence[str]]
) -> tuple[list[DiffRow], bool]:
    """The rows worth reading, and whether something had to be left out.

    ``marks`` names the findings at a (side, line). Their lines are always shown.
    """
    old, new = lines_of(before), lines_of(after)
    rows = [*_numbered(old, new)]

    def noted(row: tuple[str, int | None, int | None]) -> list[str]:
        _, a, b = row
        names = [
            *(marks.get(("base", a + 1), ()) if a is not None else ()),
            *(marks.get(("head", b + 1), ()) if b is not None else ()),
        ]
        return list(dict.fromkeys(names))

    found = {index: names for index, row in enumerate(rows) if (names := noted(row))}

    def near(indexes: Iterable[int]) -> dict[int, None]:
        reach = range(-AROUND, AROUND + 1)
        wanted = (index + step for index in indexes for step in reach)
        return {index: None for index in wanted if 0 <= index < len(rows)}

    changed = [index for index, (kind, _, _) in enumerate(rows) if kind != "same"]
    wanted = [*(near(found) | near(changed))]
    shown = sorted(wanted[:MAX_ROWS])
    truncated = len(wanted) > MAX_ROWS

    def line(lines: list[str], at: int | None) -> tuple[int | None, str | None]:
        nonlocal truncated
        if at is None:
            return None, None
        truncated |= len(lines[at]) > MAX_LINE
        return at + 1, lines[at][:MAX_LINE]

    result: list[DiffRow] = []
    last = -1
    for index in [*shown, len(rows)]:
        if index > last + 1:
            _, a, b = rows[last + 1]
            result.append(
                DiffRow(
                    kind="gap",
                    base_line=None if a is None else a + 1,
                    head_line=None if b is None else b + 1,
                )
            )
        if index < len(rows):
            kind, a, b = rows[index]
            base_line, base_text = line(old, a)
            head_line, head_text = line(new, b)
            result.append(
                DiffRow(
                    kind=kind,  # type: ignore[arg-type]
                    base_line=base_line,
                    base_text=base_text,
                    head_line=head_line,
                    head_text=head_text,
                    findings=found.get(index, []),
                )
            )
        last = index
    return result, truncated


__all__ = ["align", "lines_of", "side_by_side", "text_of"]

"""Side-by-side rows: what is aligned, what is shown and what is left out."""

import random
import time
from itertools import pairwise

import pytest

from turul.review.compare import MAX_LINE, MAX_ROWS, align, lines_of, side_by_side, text_of


def rows(before, after, marks=None):
    found, truncated = side_by_side(before, after, marks or {})
    assert not truncated
    return [(r.kind, r.base_line, r.head_line) for r in found]


def numbered(count, **changes):
    lines = [changes.get(f"l{n}", f"line {n}") for n in range(1, count + 1)]
    return "\n".join(line for line in lines if line is not None) + "\n"


def test_replaced_added_and_removed_lines_are_paired():
    assert rows("a\nb\nc\n", "a\nx\nc\nd\n") == [
        ("same", 1, 1),
        ("changed", 2, 2),
        ("same", 3, 3),
        ("added", None, 4),
    ]
    assert rows("a\nb\nc\n", "a\nc\n") == [("same", 1, 1), ("removed", 2, None), ("same", 3, 2)]


def test_whole_files_can_appear_and_disappear():
    assert rows("", "a\nb\n") == [("added", None, 1), ("added", None, 2)]
    assert rows("a\nb\n", "") == [("removed", 1, None), ("removed", 2, None)]
    assert rows("", "") == []


def test_unchanged_stretches_become_gaps_that_say_where_they_start():
    found = rows(numbered(40), numbered(40, l20="new"))
    assert found[0] == ("gap", 1, 1) and found[-1] == ("gap", 26, 26)
    assert [line for kind, line, _ in found if kind != "gap"] == list(range(15, 26))


def test_a_finding_far_from_any_change_is_shown_with_its_name():
    text = numbered(100)
    found, _ = side_by_side(text, text, {("head", 70): ["f1", "f2"], ("base", 70): ["f1"]})
    marked = [row for row in found if row.findings]
    assert [(row.head_line, row.findings) for row in marked] == [(70, ["f1", "f2"])]
    assert [row.head_line for row in found if row.kind == "same"] == list(range(65, 76))


def test_a_finding_outside_the_file_is_ignored():
    text = numbered(3)
    assert side_by_side(text, text, {("head", 9): ["f1"], ("base", 0): ["f2"]})[0][0].kind == "gap"


def test_repeated_lines_do_not_move_the_change():
    before = "{\n  a\n}\n{\n  b\n}\n"
    after = "{\n  a\n}\n{\n  new\n}\n{\n  b\n}\n"
    found = rows(before, after)
    assert [kind for kind, _, _ in found].count("added") == 3
    assert not {"changed", "removed"} & {kind for kind, _, _ in found}


def test_alignment_is_always_equal_and_in_order():
    pick = random.Random(7)  # noqa: S311
    for _ in range(300):
        before = [pick.choice("abcdef{}") for _ in range(pick.randrange(30))]
        after = [pick.choice("abcdef{}") for _ in range(pick.randrange(30))]
        pairs = align(before, after)
        assert all(before[a] == after[b] for a, b in pairs)
        assert all(a < c and b < d for (a, b), (c, d) in pairwise(pairs))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["x", "y"] * 40_000, ["y", "x", "x"] * 30_000),
        ([f"a{n}" for n in range(80_000)], [f"a{n}" for n in reversed(range(80_000))]),
        ([f"a{n}" for n in range(80_000)], [f"b{n}" for n in range(80_000)]),
    ],
    ids=["repeated", "reversed", "unrelated"],
)
def test_hostile_files_are_compared_in_bounded_time(before, after):
    started = time.monotonic()
    found, truncated = side_by_side("\n".join(before), "\n".join(after), {("head", 60_000): ["f"]})
    assert time.monotonic() - started < 15
    assert truncated and len([row for row in found if row.kind != "gap"]) == MAX_ROWS
    assert [row.head_line for row in found if row.findings] == [60_000]


def test_long_lines_are_cut_and_reported():
    found, truncated = side_by_side("a\n", "b" * (MAX_LINE + 1) + "\n", {})
    assert truncated and len(found[0].head_text) == MAX_LINE


def test_line_endings_alone_are_no_difference():
    assert {kind for kind, _, _ in rows("a\r\nb\r\n", "a\nb")} == {"gap"}
    assert lines_of("a\r\nb\n\n") == ["a", "b", ""] and lines_of("") == []


def test_text_is_decoded_and_binary_files_are_not():
    assert text_of(b"\xef\xbb\xbfa") == "a"
    assert text_of("é".encode("utf-16")) == "é"
    assert text_of(b"caf\xe9") == "caf\ufffd"
    assert text_of(b"\x89PNG\0\0") is None

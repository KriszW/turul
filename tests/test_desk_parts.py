"""What to look at first, and which part of a text to show."""

import json
import math
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from turul.ask.desk import CELL, PAGE, cell, opening, paged, passage
from turul.ask.impact import Named, named_changes
from turul.contracts import MAX_PENDING, Lookup, LookupRequest
from turul.errors import Invalid, NotFound


def test_what_a_question_names_is_looked_up_first():
    def planned(question):
        return [(item.tool, item.reference or item.about) for item in opening(question)[1:]]

    assert opening("Why?") == [Lookup(tool="search", about="Why?")]
    assert planned("Is SHOP-12 done, and what about work item 81?") == [
        ("open", "SHOP-12"),
        ("open", "81"),
    ]
    assert planned("What did PR #102 say about commit 3f2a91c?") == [
        ("open", "change 102"),
        ("open", "commit 3f2a91c"),
        ("impact", "change 102"),
    ]
    assert planned("Who receives OrderPlaced or order.placed?") == [
        ("related", "order.placed"),
        ("related", "OrderPlaced"),
    ]
    assert planned("Who calls POST /orders/{id}/cancel?")[0][0] == "related"
    for now in ("Is production broken?", "Why are orders timing out?", "What was deployed?"):
        assert planned(now) == [("state", "")]
    assert planned("Why is an order written in one transaction?") == []
    # Numbers and long words alone are not names of anything.
    assert planned("Did 1234567 customers pay in February?") == []


def test_a_page_has_the_lines_that_were_asked_for():
    text = "\n".join(f"line {number}" for number in range(1, 101)) + "\n"
    whole = paged(text)
    assert (whole.first, whole.last, whole.total, whole.cut) == (1, 100, 100, False)
    part = paged(text, 10, 12)
    assert (part.text, part.cut) == ("line 10\nline 11\nline 12", True)
    assert paged(text, 99, 500).last == 100
    start, end = paged(text, most=40), paged(text, end=True, most=40)
    assert (start.first, end.last) == (1, 100) and start.cut and end.cut
    assert start.text == "line 1\nline 2\nline 3\nline 4\nline 5"
    assert end.text.endswith("line 99\nline 100") and len(end.text) <= 40
    assert paged("").total == 0
    for first, last in ((101, 0), (5, 4)):
        with pytest.raises(Invalid, match="100 lines"):
            paged(text, first, last)


def test_one_endless_line_is_cut():
    text = "a" * PAGE + "b" * 10
    assert paged(text).text == "a" * PAGE and paged(text).cut
    assert paged(text, end=True).text.endswith("b" * 10)


def test_matching_lines_are_shown_with_what_is_around_them():
    lines = [f"line {number}" for number in range(1, 101)]
    lines[49] = "ERROR no space left"
    lines[51] = "error: no space left"
    lines[89] = "ERROR no space left"
    found = paged("\n".join(lines), about="no space LEFT")
    assert found.text.count("[line ") == 2
    assert found.text.startswith("[line 47]\nline 47") and "[line 87]" in found.text
    assert (found.first, found.last) == (47, 93)
    # Without the exact text, its words are enough.
    assert "ERROR" in paged("\n".join(lines), about="spaces left over").text
    with pytest.raises(NotFound):
        paged("\n".join(lines), about="zebra")


def test_the_best_part_of_a_long_text_is_shown():
    text = "\n\n".join([*["Nothing here to see."] * 400, "Refunds end after 30 days."])
    found = passage(text, ["refund", "day"])
    assert "Refunds end" in found.text and found.cut and len(found.text) <= 3000
    assert passage("short", ["refund"]).text == "short"


def test_a_cell_can_always_be_sent():
    at = datetime(2026, 1, 31, 9, 30, tzinfo=UTC)
    values = [None, True, 3, 1.5, math.nan, at, {"a": [1]}, "x" * (CELL + 1)]
    found = [cell(value) for value in values]
    assert found[:6] == [None, True, 3, 1.5, "nan", "2026-01-31T09:30:00Z"]
    assert found[6] == '{"a": [1]}' and "[cut after" in found[7]
    json.dumps(found, allow_nan=False)


# --- naming a change --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("change 102", Named("change", "102")),
        ("#102", Named("change", "102")),
        ("PR 102 in orders", Named("change", "102", "orders")),
        ("merge request !7 in shipping", Named("change", "7", "shipping")),
        ("commit 1a2b3c4", Named("commit", "1a2b3c4")),
        ("commit 4711 in depot", Named("commit", "4711", "depot")),
        ("feature/rename", Named("branch", "feature/rename")),
        ("branch main in ledger", Named("branch", "main", "ledger")),
    ],
)
def test_a_change_can_be_named_in_many_ways(text, expected):
    assert named_changes(text) == [expected]
    assert named_changes(f" {text} ,, change 7 in x") == [expected, Named("change", "7", "x")]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("", "say which change"),
        (" , ", "say which change"),
        ("the last thing Anna did", "name a change as"),
        ("--upload-pack=x", "name a change as"),
        (", ".join(["change 1"] * 9), "at most 8"),
    ],
)
def test_what_names_no_change_is_refused(text, said):
    with pytest.raises(Invalid, match=said):
        named_changes(text)


@pytest.mark.parametrize(
    ("lookup", "pending"),
    [
        ({"tool": "search", "about": "x"}, [{"path": "a.cs", "text": ""}]),
        ({"tool": "impact"}, [{"path": "a.cs", "text": ""}, {"path": "a.cs", "text": None}]),
        (
            {"tool": "impact"},
            [{"path": f"{name}.cs", "text": "x" * (MAX_PENDING // 2 + 1)} for name in "ab"],
        ),
        *(
            ({"tool": "impact"}, [{"path": path, "text": ""}])
            for path in ("/etc/passwd", "../x.cs", "a/../b.cs", "a\\b.cs", "a\0.cs", "a//b")
        ),
    ],
)
def test_uncommitted_files_that_make_no_sense_are_refused(lookup, pending):
    with pytest.raises(ValidationError):
        LookupRequest.model_validate({"profile": "x", "lookup": lookup, "pending": pending})

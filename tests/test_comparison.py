import pytest

from turul.diff import compare


def test_comparison_preserves_line_sides_and_annotations():
    old = {"a": "gone\nkept\nold\n", "b": "unchanged"}
    new = {"a": "kept\nnew\nextra", "b": "unchanged", "c": "created"}
    notes = [{"path": "a", "line": 1, "side": "base"}, {"path": "a", "line": 2, "side": "head"}]
    result = compare(old, new, notes, 0)
    assert result.files == ["a", "c"]
    assert [(r.base, r.head, r.findings) for r in result.rows] == [
        (1, None, [0]),
        (2, 1, []),
        (3, 2, [1]),
        (None, 3, []),
    ]
    assert "".join(r.left for r in result.rows) == old["a"]
    assert "".join(r.right for r in result.rows) == new["a"]
    assert compare(old, new, notes, 1).rows[0].kind == "insert"
    assert compare(new, old, [], 1).rows[0].kind == "delete"
    assert compare(old, old, [], 0).selected is None
    with pytest.raises(IndexError):
        compare(old, new, [], 2)


def test_oversized_comparison_is_reported_without_partial_source():
    result = compare({}, {"huge": "line\n" * 3000}, [], 0)
    assert result.omitted and not result.rows

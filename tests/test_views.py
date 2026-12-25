"""Parts of the review detail that need no server."""

from datetime import UTC, datetime

import pytest

from turul.contracts import Fact
from turul.errors import NotFound
from turul.privacy import Tokenizer
from turul.review.views import MAX_NODES, graph_view, shielded

NOW = datetime.now(UTC)


def node(name, change="unchanged"):
    return {
        "id": name,
        "source": "orders",
        "side": "head",
        "kind": "method",
        "name": name,
        "language": "csharp",
        "path": "a.cs",
        "line": 1,
        "change": change,
    }


def edge(origin, target):
    return {
        "kind": "call",
        "origin": origin,
        "target": target,
        "resolution": "exact",
        "path": "a.cs",
        "line": 1,
    }


def view(nodes, edges, focus=None, depth=2):
    found = graph_view(nodes, edges, NOW, focus, depth)
    return [n.id for n in found.nodes], len(found.edges), found.truncated


def test_what_is_closest_to_the_change_survives_a_large_graph():
    nodes = [node(f"n{at}") for at in range(MAX_NODES * 2)]
    nodes[-1] = node("last", "changed")
    edges = [edge("n5", "last"), edge("n6", "n5"), edge("n7", "n8")]
    names, links, truncated = view(nodes, edges)
    assert names[:3] == ["last", "n5", "n6"]
    assert len(names) == MAX_NODES and truncated and links == 3


def test_a_focus_ends_after_its_depth_in_both_directions():
    nodes = [node(name) for name in "abcdef"]
    edges = [edge("a", "b"), edge("b", "c"), edge("c", "d"), edge("e", "b"), edge("d", "a")]
    assert view(nodes, edges, "b", 1) == (["b", "a", "c", "e"], 3, False)
    assert set(view(nodes, edges, "b", 2)[0]) == set("abcde")
    assert view(nodes, edges, "f", 6) == (["f"], 0, False)


def test_graphs_without_changes_or_nodes_are_shown_as_they_are():
    assert view([node("a"), node("b")], []) == (["a", "b"], 0, False)
    assert view([], []) == ([], 0, False)
    with pytest.raises(NotFound):
        view([], [], "a")


def test_every_text_of_a_sensitive_fact_is_tokenized_the_same_way():
    fact = Fact(
        provider="logs",
        kind="query",
        title="Errors of ann@example.org",
        reference="ann@example.org/1",
        attributes={"caller": "ann@example.org", "count": 3, "ok": True, "none": None},
        text="ann@example.org then bob@example.org",
        observed_at=NOW,
        sensitive=True,
    )
    found = shielded(fact, Tokenizer())
    assert (found.title, found.reference) == ("Errors of <email:1>", "<email:1>/1")
    assert found.attributes == {"caller": "<email:1>", "count": 3, "ok": True, "none": None}
    assert (found.text, found.redacted) == ("<email:1> then <email:2>", 5)
    public = fact.model_copy(update={"sensitive": False})
    assert shielded(public, Tokenizer()) == public

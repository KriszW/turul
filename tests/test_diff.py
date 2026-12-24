import pytest

from turul.intelligence import analyze
from turul.review import cited


@pytest.mark.parametrize(
    "after,expected",
    [
        ("def run(): return greet()", ["removed_symbol"]),
        ("def run(): return 42", []),
        ("def run(): return greet()\ndef greet(): return 42", []),
    ],
)
def test_change_against_unchanged_caller(after, expected):
    before = "def run(): return greet()\ndef greet(): return 1"
    graph = analyze({"app/code.py": before}, {"app/code.py": after})
    assert [c["rule"] for c in cited(graph)] == expected


def test_cross_language_breakage():
    before = {
        "seller/Order.cs": "public record Order(string Id);",
        "buyer/use.ts": "function notify(order: Order) { alert(order.Id); }",
    }
    after = {**before, "seller/Order.cs": "public record Order(int Id);"}
    graph = analyze(before, after)
    assert graph == analyze(before, after)
    (candidate,) = cited(graph)
    assert candidate["rule"] == "changed_field_type"
    assert "buyer/use.ts" in candidate["detail"]


def test_topic_survives_last_publisher_removal():
    publisher = 'function send() { bus.publish("orders", order); }'
    before = {"seller/send.ts": publisher, "buyer/read.js": 'bus.subscribe("orders", receive);'}
    after = {**before, "seller/send.ts": "function send() {}"}
    (finding,) = cited(analyze(before, after))
    assert finding["rule"] == "missing_producer"
    assert not cited(analyze(before, {**after, "new/send.ts": publisher}))
    assert not cited(analyze(before, {}))

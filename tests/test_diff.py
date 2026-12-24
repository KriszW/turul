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
    subscriber = {"buyer/read.js": before["buyer/read.js"]}
    assert not cited(analyze(before, {**subscriber, "new/send.ts": publisher}))
    assert [f["rule"] for f in cited(analyze(before, subscriber))] == ["missing_producer"]


def test_publisher_removal_still_affects_local_callers():
    caller = "function run() { send(); }"
    before = {
        "seller/send.ts": 'function send() { bus.publish("orders", order); }\n' + caller,
        "buyer/read.js": 'bus.subscribe("orders", receive);',
    }
    graph = analyze(before, {**before, "seller/send.ts": caller})
    findings = cited(graph)
    assert sorted(f["rule"] for f in findings) == ["missing_producer", "removed_symbol"]
    assert "run at seller/" in next(f["detail"] for f in findings if f["rule"] == "removed_symbol")


@pytest.mark.parametrize(
    "path,valid,broken",
    [
        ("app/code.py", "def calculate(): return 1", "def calculate("),
        ("app/event.json", '{"title":"Order","properties":{"Id":{}}}', '{"title":'),
        ("app/events.js", 'bus.publish("orders", item);', "bus.publish("),
    ],
)
def test_malformed_files_are_not_evidence_of_deletion(path, valid, broken):
    before = {
        path: valid,
        "app/shop.py": "def checkout(): return calculate()",
        "buyer/show.ts": "function show(order: Order) { print(order.Id); }",
        "buyer/events.js": 'bus.subscribe("orders", receive);',
        "app/notes.txt": "unsupported",
    }
    graph = analyze(before, {**before, path: broken})
    assert not cited(graph)
    assert not any(c["path"] == path for c in graph["changes"])
    assert graph["unparsed_files"] == {"base": [], "head": [path]}
    assert graph["unsupported_files"] == {"base": 1, "head": 1}


def test_custom_analyzer_participates_in_diff_and_fails_closed():
    from turul.intelligence.models import Declaration, Reference

    class Example:
        language = "example"

        def parse(self, path, text):
            if text == "broken":
                raise RuntimeError("adapter unavailable")
            file = Declaration(path, "file", 1)
            if text:
                file.children.append(Declaration(text, "function", 1))
            file.references.append(Reference("calls", "greet", 2))
            return file

    adapters = {".example": Example()}
    before = {"app/code.example": "greet"}
    with pytest.raises(RuntimeError, match="adapter unavailable"):
        analyze(before, {"app/code.example": "broken"}, analyzers=adapters)
    (finding,) = cited(analyze(before, {"app/code.example": ""}, analyzers=adapters))
    assert finding["rule"] == "removed_symbol"

import pytest

from turul.intelligence.syntax import ANALYZERS


@pytest.mark.parametrize(
    "suffix,source",
    [
        (".cs", "public record Event(string Id, int? Count);"),
        (".ts", "export interface Event { Id: string; Count?: number; }"),
        (".py", "class Event:\n    Id: str\n    Count: int | None = None"),
        (".json", '{"title":"Event","properties":{"Id":{}, "Count":{}},"required":["Id"]}'),
    ],
)
def test_contract_fields(suffix, source):
    file = ANALYZERS[suffix].parse("service/event" + suffix, source)
    (event,) = file.children
    assert event.name == "Event"
    assert [(p.name, p.required) for p in event.children] == [("Id", True), ("Count", False)]


def test_only_executable_calls_and_literal_topics():
    file = ANALYZERS[".js"].parse(
        "client/index.js",
        """
        // bus.publish("orders", msg)
        const example = 'bus.subscribe("orders", receive)';
        bus.subscribe(`orders.${suffix}`, receive);
        bus.subscribe("actual", receive);
    """,
    )
    assert [(r.kind, r.name, r.handler) for r in file.references if r.kind == "consumes"] == [
        ("consumes", "actual", "receive")
    ]
    assert not any(r.kind == "produces" for r in file.references)

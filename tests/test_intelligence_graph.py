from turul.intelligence.graph import Snapshot
from turul.intelligence.models import Declaration, Reference


def test_graph_traces_contract_to_remote_handler_and_dependent():
    graph = Snapshot(
        "head",
        {
            "api/Order.cs": """
            public record Order(string Id);
            class Sender { void Send(Order data) { bus.Publish("orders", data); } }
        """,
            "alerts/notify.ts": """
            function notify(order: Order) { alert(order.Id); }
            bus.subscribe("orders", notify);
            function start(order: Order) { notify(order); }
        """,
        },
    )
    names = {node.id: node.name for node in graph.nodes.values()}
    edges = {(names[e.source], e.kind, names[e.target]) for e in graph.edges}
    assert {
        ("Send", "produces", "orders"),
        ("notify", "consumes", "orders"),
        ("Send", "delivers", "notify"),
        ("start", "calls", "notify"),
        ("notify", "references", "Id"),
    } <= edges
    assert all(set(e.evidence) <= graph.nodes.keys() for e in graph.edges)
    impact = graph.impact(graph.by_name["Id"][0])
    assert {"Send", "notify", "start"} <= {names[i] for i in impact}


def test_no_ambiguous_calls_or_cross_repository_name_only_calls():
    graph = Snapshot(
        "base",
        {
            "api/a.py": "def run(): process()",
            "api/b.py": "def process(): return 42",
            "api/c.py": "def process(): return 23",
            "other/a.py": "def dispatch(): run()",
        },
    )
    assert not any(edge.kind == "calls" for edge in graph.edges)


def test_language_adapter_can_contribute_without_modifying_resolver():
    class Example:
        language = "example"

        def parse(self, path, text):
            return Declaration(path, "file", 1, references=[Reference("produces", text, 1)])

    graph = Snapshot("head", {"x/data.example": "order"}, {".example": Example()})
    assert graph.producers["order"]

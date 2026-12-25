"""What each language adapter extracts, and that all of them agree on the meaning."""

import pytest

from turul.intelligence.languages import LANGUAGES, parse_file, read_manifest, walker_for

from .graphs import comparison, rules, world

# One small service per language: it publishes and consumes a message, serves two
# endpoints, calls another service, and reads one required and one optional setting.
SERVICES = {
    "csharp": {
        "src/App.cs": """
            namespace Demo;
            public record Paid(string OrderId, long Amount);
            [Route("payments")]
            public class PaymentsController : ControllerBase
            {
                private readonly IBus _bus;
                private readonly HttpClient _http;
                [Authorize]
                [HttpPost("{id}")]
                public async Task Pay(string id)
                {
                    var key = Environment.GetEnvironmentVariable("PAY_KEY");
                    var mode = Environment.GetEnvironmentVariable("PAY_MODE") ?? "live";
                    await _bus.PublishAsync("payments.paid", new Paid(id, 5));
                    await _http.GetAsync($"/orders/{id}");
                }
                [HttpGet("status")]
                public string Status() => "ok";
            }
            public class Worker : IConsumer<Paid>
            {
                public Task Consume(ConsumeContext<Paid> context)
                {
                    Console.WriteLine(context.Message.OrderId);
                    return Task.CompletedTask;
                }
            }
        """
    },
    "typescript": {
        "src/app.ts": """
            import { bus } from "./bus";
            export interface Paid { orderId: string; amount: number }
            export function start(app: Express, requireAuth: Handler) {
              app.post("/payments/:id", requireAuth, async (req, res) => {
                const key = process.env.PAY_KEY;
                const mode = process.env.PAY_MODE ?? "live";
                const paid: Paid = { orderId: req.params.id, amount: 5 };
                await bus.publish("payments.paid", paid);
                await fetch(`${base}/orders/${req.params.id}`);
              });
              app.get("/payments/status", (req, res) => res.send("ok"));
              bus.subscribe("payments.paid", (event: Paid) => { console.log(event.orderId); });
            }
        """
    },
    "python": {
        "app/main.py": """
            import os
            from dataclasses import dataclass
            @dataclass
            class Paid:
                orderId: str
                amount: int
            @app.post("/payments/{id}")
            async def pay(id: str, user=Depends(current_user)):
                key = os.environ["PAY_KEY"]
                mode = os.getenv("PAY_MODE", "live")
                await bus.publish("payments.paid", Paid(id, 5))
                await client.get(f"/orders/{id}")
            @app.get("/payments/status")
            def status():
                return "ok"
            @bus.subscribe("payments.paid")
            async def on_paid(event: Paid):
                print(event.orderId)
        """
    },
    "java": {
        "src/App.java": """
            package demo;
            record Paid(String orderId, long amount) {}
            @RequestMapping("/payments")
            class Payments {
                private KafkaTemplate kafka;
                private RestTemplate restTemplate;
                @Value("${pay.mode:live}") private String mode;
                @PreAuthorize("isAuthenticated()")
                @PostMapping("/{id}")
                void pay(@PathVariable String id) {
                    String key = System.getenv("PAY_KEY");
                    kafka.send("payments.paid", new Paid(id, 5));
                    restTemplate.getForObject("/orders/" + id, String.class);
                }
                @GetMapping("/status")
                String status() { return "ok"; }
                @KafkaListener(topics = "payments.paid")
                void onPaid(Paid event) { System.out.println(event.orderId()); }
            }
        """
    },
    "go": {
        "go.mod": "module demo.example/pay\n",
        "main.go": """
            package main
            type Paid struct {
                OrderID string `json:"orderId"`
                Amount  int64  `json:"amount"`
            }
            func serve(mux *http.ServeMux, bus Bus) {
                mux.HandleFunc("POST /payments/{id}", requireAuth(pay))
                mux.HandleFunc("GET /payments/status", status)
                key := os.Getenv("PAY_KEY")
                bus.Publish("payments.paid", Paid{OrderID: key, Amount: 5})
                http.Get(base + "/orders/" + key)
                bus.Subscribe("payments.paid", func(data []byte) {
                    var event Paid
                    if err := json.Unmarshal(data, &event); err != nil {
                        return
                    }
                    log.Println(event.OrderID)
                })
            }
            func pay(w http.ResponseWriter, r *http.Request) {}
            func status(w http.ResponseWriter, r *http.Request) {}
        """,
    },
}


@pytest.mark.parametrize("language", SERVICES)
def test_every_language_produces_the_same_facts(language):
    found = comparison(service=SERVICES[language])
    graph = found.head.graphs["service"]
    assert not any(file.broken for file in graph.files.values())

    topics = {
        name: (len(topic.publishers), len(topic.subscribers))
        for name, topic in found.head.topics.items()
    }
    if language == "csharp":  # MassTransit subscribes by message type, not by name.
        assert topics == {"payments.paid": (1, 0), "type:paid": (0, 1)}
    else:
        assert topics == {"payments.paid": (1, 1)}
    published = next(t for t in found.head.topics.values() if t.publishers).publishers[0]
    consumed = next(t for t in found.head.topics.values() if t.subscribers).subscribers[0]
    shape = found.head.payload(published)
    assert shape and set(shape.fields) == {"orderid", "amount"} and shape.complete
    assert {item.name.lower() for item in found.head.consumed(consumed)[1]} == {"orderid"}

    endpoints = {
        entity.name: found.authorized(found.head, source, entity)
        for source, entity in found.head.endpoints()
    }
    assert endpoints == {"POST /payments/{}": True, "GET /payments/status": False}
    assert [(site.reference.method, path) for site, path in found.head.requests] == [
        ("GET", "/orders/{}")
    ]
    settings = {
        item.name.lower(): item.default for item in graph.references if item.kind == "config"
    }
    required = {name for name, default in settings.items() if not default}
    assert required == {"pay_key"}


def test_every_supported_language_has_a_service_fixture():
    assert set(LANGUAGES) - {"javascript"} == set(SERVICES)


REMOVALS = {
    "csharp": (
        "src/Store.cs",
        "namespace D; public class Store { public void Save(int a) {} public void Load() {} }",
        "Save",
        "Keep",
        {
            "src/Use.cs": "namespace D; public class Use { private readonly Store _s; "
            "public void Run() { _s.Save(1); } }"
        },
    ),
    "typescript": (
        "src/store.ts",
        "export class Store { save(a: number) {} load() {} }",
        "save",
        "keep",
        {
            "src/use.ts": "import { Store } from './store';\n"
            "export function run(s: Store) { s.save(1); }"
        },
    ),
    "python": (
        "app/store.py",
        "class Store:\n    def save(self, a): pass\n    def load(self): pass\n",
        "save",
        "keep",
        {"app/use.py": "from app.store import Store\ndef run(s: Store):\n    s.save(1)\n"},
    ),
    "java": (
        "src/Store.java",
        "package d; class Store { void save(int a) {} void load() {} }",
        "save",
        "keep",
        {"src/Use.java": "package d; class Use { Store s; void run() { s.save(1); } }"},
    ),
    "go": (
        "store/store.go",
        "package store\ntype Store struct{}\nfunc (s *Store) Save(a int) {}\n",
        "Save",
        "Keep",
        {
            "go.mod": "module d.example/app\n",
            "main.go": 'package main\nimport "d.example/app/store"\n'
            "func run(s *store.Store) { s.Save(1) }\n",
        },
    ),
}


@pytest.mark.parametrize("language", REMOVALS)
def test_a_renamed_method_breaks_only_callers_that_were_not_updated(language):
    path, text, old, new, users = REMOVALS[language]
    base = {path: text, **users}
    renamed = {path: text.replace(old, new)}

    [candidate] = comparison(service=(base, renamed)).candidates()
    assert (candidate.rule, candidate.strength) == ("symbol_removed", "proven")
    assert candidate.params["symbol"] == f"Store.{old}"
    assert [atom.role for atom in candidate.atoms] == ["change", "change", "dependent"]

    updated = {name: body.replace(f".{old}(", f".{new}(") for name, body in users.items()}
    assert rules(comparison(service=(base, renamed | updated))) == []


@pytest.mark.parametrize("language", REMOVALS)
def test_a_new_required_parameter_breaks_existing_calls(language):
    path, text, _, _, users = REMOVALS[language]
    base = {path: text, **users}
    wider = text.replace("int a", "int a, int b").replace("a: number", "a: number, b: number")
    wider = wider.replace("self, a", "self, a, b").replace("(a int)", "(a int, b int)")
    assert wider != text
    [candidate] = comparison(service=(base, {path: wider})).candidates()
    assert (candidate.rule, candidate.strength) == ("call_mismatch", "proven")


@pytest.mark.parametrize(
    ("language", "optional"),
    [("csharp", "int a, int b = 0"), ("typescript", "a: number, b?: number"), ("python", "")],
)
def test_a_new_optional_parameter_is_compatible(language, optional):
    path, text, _, _, users = REMOVALS[language]
    wider = text.replace("int a", optional).replace("a: number", optional)
    wider = text.replace("self, a", "self, a, b=0") if language == "python" else wider
    assert wider != text
    assert rules(comparison(service=({path: text, **users}, {path: wider}))) == []


@pytest.mark.parametrize("language", REMOVALS)
def test_unknown_receivers_are_never_reported_as_missing(language):
    """A base type we cannot see may declare the member."""
    path, text, old, _, users = REMOVALS[language]
    outside = (
        text.replace("class Store", "class Store : External")
        if language == "csharp"
        else text.replace("class Store", "class Store extends External")
        if language in ("typescript", "java")
        else text.replace("class Store:", "class Store(External):")
        if language == "python"
        else text.replace("struct{}", "struct{ external.Base }")
    )
    head = {path: outside, **{name: body.replace(old, "Other") for name, body in users.items()}}
    assert rules(comparison(service=({path: outside, **users}, head))) == []


@pytest.mark.parametrize("language", REMOVALS)
def test_a_syntax_error_is_reported_as_unparsed_and_not_as_deleted_code(language):
    from turul.intelligence.analyze import Analyzer

    from .graphs import snapshot

    path, text, _, _, users = REMOVALS[language]
    broken = text[: len(text) // 2] + " %%% ((("
    analyzed = Analyzer().pair(
        "service",
        snapshot("base", {path: text, **users}),
        snapshot("head", {path: broken, **users}),
    )
    assert analyzed.unparsed == ([], [path])
    assert analyzed.head.files[path] is analyzed.base.files[path]


def test_reformatting_and_comments_are_not_changes():
    for language, files in SERVICES.items():
        path, text = next((p, t) for p, t in files.items() if walker_for(p))
        comment = "# note" if language == "python" else "// note"
        edited = {path: comment + "\n\n" + text.replace("\n", "\n\n")}
        found = comparison(service=(files, edited))
        assert found.deltas["service"].changes == [], language


def test_package_names_link_repositories():
    shared = {
        "package.json": '{"name": "@demo/shared"}',
        "src/index.ts": "export * from './money';",
        "src/money.ts": "export function format(cents: number) { return cents; }",
    }
    client = {
        "src/page.ts": "import { format } from '@demo/shared';\nexport const text = format(5);"
    }
    linked = world(client=client, shared=shared)
    [(_, resolution)] = [
        item for item in linked.links(linked.graphs["client"]) if item[0].name == "format"
    ]
    assert (resolution.source, resolution.quality) == ("shared", "declared")

    removed = comparison(
        shared=(shared, {"src/money.ts": "export function show(cents: number) { return cents; }"}),
        client=client,
    )
    [candidate] = removed.candidates()
    assert (candidate.rule, candidate.strength) == ("symbol_removed", "indicated")
    assert candidate.rollouts == ["primary-first", "combined"]


@pytest.mark.parametrize(
    ("path", "data", "expected"),
    [
        ("go.mod", b"module a.example/b\n\ngo 1.24\n", {"go:": "a.example/b"}),
        ("web/package.json", b'{"name": "@a/b"}', {"npm:web": "@a/b"}),
        ("package.json", b"{not json", {}),
        ("package.json", b"[1, 2]", {}),
        ("go.mod", b"\xff\xfe", {}),
    ],
)
def test_manifests(path, data, expected):
    assert read_manifest(path, data) == expected


@pytest.mark.parametrize("path", ["a.cs", "a.ts", "a.tsx", "a.js", "a.py", "a.java", "a.go"])
@pytest.mark.parametrize("data", [b"", b"\xff\xfe\x00", b"(" * 20_000, b"}}}} class", b"\0" * 100])
def test_hostile_files_never_crash_the_parser(path, data):
    parse_file(path, data, {})

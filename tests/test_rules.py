"""Every rule with the change it exists for and the harmless change that looks like it."""

from datetime import UTC, datetime

import pytest

from lab.simulator.repositories import load_shop
from turul.contracts import Fact
from turul.intelligence.analyze import Analyzer, Snapshot
from turul.intelligence.rules import RULES, Comparison

from .graphs import comparison, rules


def shop(primary: str, **changes: int) -> Comparison:
    """The synthetic shop with the given change number applied to each named source."""
    repositories, analyzer = load_shop(), Analyzer()
    pairs = {}
    for name in [primary, *(name for name in repositories if name != primary)]:
        repository = repositories[name]
        base = head = repository.branches["main"]
        if name in changes:
            head = repository.changes[changes[name]].head
        found = analyzer.pair(
            name,
            Snapshot(base, repository.commits[base]),
            Snapshot(head, repository.commits[head]),
        )
        pairs[name] = (found.base, found.head)
    return Comparison(primary, pairs)


def workload(source: str, *keys: str, complete: bool = True) -> Fact:
    return Fact(
        provider="cluster",
        kind="workload",
        title=f"deployment/{source}",
        reference=f"shop/deployment/{source}",
        source=source,
        keys=list(keys),
        keys_complete=complete,
        observed_at=datetime.now(UTC),
    )


# --- the shop -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (101, ["message_field_missing", "message_field_missing"]),
        (102, ["authorization_removed"]),
        (103, []),
        (104, []),
        (105, ["endpoint_removed"]),
        (106, ["tests_removed", "transaction_removed"]),
    ],
)
def test_shop_changes(change, expected):
    assert rules(shop("orders", orders=change)) == expected


def test_a_coordinated_change_is_safe_only_when_deployed_together():
    found = shop("orders", orders=101, shipping=7).candidates()
    by_consumer = {
        (item.params["consumer"], item.params["field"]): item.rollouts
        for item in found
        if item.rule == "message_field_missing"
    }
    assert by_consumer == {
        ("shipping", "customerId"): ["primary-first"],
        ("shipping", "buyerId"): ["related-first"],
        ("notifications", "customerId"): ["primary-first", "combined"],
    }


def test_every_candidate_cites_a_change_and_has_complete_wording():
    seen = set()
    for change in (101, 102, 104, 105, 106):
        for item in shop("orders", orders=change).candidates([workload("orders", "OTHER")]):
            seen.add(item.rule)
            assert any(atom.role == "change" for atom in item.atoms)
            rule = RULES[item.rule]
            for text in (rule.title, rule.explanation, rule.verify):
                assert "{" not in text.format(**item.params).replace("{}", "")
    assert len(seen) == 6


def test_fingerprints_survive_moved_lines_but_not_different_problems():
    [other] = shop("orders", orders=102).candidates()
    head = CONTROLLER.replace("    [Authorize]\n", "", 1)
    moved = head.replace("namespace D;", "\n\n\nnamespace D;")
    [one] = comparison(api=({"A.cs": CONTROLLER}, {"A.cs": head})).candidates()
    [two] = comparison(api=({"A.cs": CONTROLLER}, {"A.cs": moved})).candidates()
    assert one.atoms[0].line == two.atoms[0].line != two.atoms[1].line
    assert one.fingerprint == two.fingerprint != other.fingerprint


# --- settings -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (workload("orders", "ORDERS_DATABASE"), ["config_missing"]),
        (workload("orders", "PAYMENTS_URL"), []),
        (workload("orders", "Payments__Url"), []),
        (workload("orders", "ORDERS_DATABASE", complete=False), []),
        (workload("shipping", "ORDERS_DATABASE"), []),
    ],
)
def test_a_new_setting_is_reported_only_against_a_complete_list(fact, expected):
    assert rules(shop("orders", orders=104), [fact]) == expected


def test_a_setting_with_a_default_is_not_required():
    base = {"a.ts": "export function go() {}"}
    for text, expected in (
        ("export function go() { return process.env.NEW_URL; }", ["config_missing"]),
        ("export function go() { return process.env.NEW_URL ?? 'x'; }", []),
    ):
        assert rules(comparison(web=(base, {"a.ts": text})), [workload("web")]) == expected


# --- authorization ----------------------------------------------------------------

CONTROLLER = """
namespace D;
[Route("items")]
public class ItemsController : ControllerBase
{
    [Authorize]
    [HttpDelete("{id}")]
    public Task Delete(string id) { return _store.RemoveAsync(id); }
    [Authorize]
    [HttpGet("{id}")]
    public Task Get(string id) { return _store.GetAsync(id); }
}
"""


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        # Moved to the class, so everything is still protected.
        (CONTROLLER.replace("    [Authorize]\n", "").replace("[Route", "[Authorize]\n[Route"), []),
        # Replaced by an explicit public marker: the protection is still gone.
        (CONTROLLER.replace("[Authorize]", "[AllowAnonymous]", 1), ["authorization_removed"]),
        (CONTROLLER.replace("    [Authorize]\n", "", 1), ["authorization_removed"]),
    ],
)
def test_removed_authorization(head, expected):
    assert rules(comparison(api=({"src/A.cs": CONTROLLER}, {"src/A.cs": head}))) == expected


def test_authorization_that_moves_to_the_application_is_not_reported():
    start = "var app = builder.Build();\napp.MapControllers();\n"
    base = {"src/A.cs": CONTROLLER, "src/Program.cs": start}
    head = {
        "src/A.cs": CONTROLLER.replace("    [Authorize]\n", ""),
        "src/Program.cs": start.replace("ers();", "ers().RequireAuthorization();"),
    }
    assert rules(comparison(api=(base, head))) == []


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ("", ["endpoint_without_authorization"]),
        ("[AllowAnonymous]", []),
        ("[Authorize]", []),
    ],
)
def test_a_new_endpoint_next_to_protected_ones(attributes, expected):
    added = (
        f'    {attributes}\n    [HttpPost("import")]\n    public Task Import() {{ return x; }}\n}}'
    )
    head = CONTROLLER.rstrip().removesuffix("}") + added
    assert rules(comparison(api=({"src/A.cs": CONTROLLER}, {"src/A.cs": head}))) == expected


# --- behaviour ----------------------------------------------------------------------

DEBIT = """        await db.run("insert into debit values (1)")
        await db.run("insert into credit values (1)")
"""
MOVE = "    async with session.begin():\n" + DEBIT
OUTBOX = """    try:
        await db.run("insert into outbox values (1)")
    except Exception:
        print("failed")
"""
LEDGER = {
    "app/db.py": "class Db:\n    async def run(self, sql): pass\n",
    "app/ledger.py": f"""
import asyncio
from app.db import Db

lock = asyncio.Lock()

async def move(db: Db, session, amount):
{MOVE}
async def count(db: Db):
    async with lock:
        await db.run("update totals set n = n + 1")

async def notify(db: Db):
{OUTBOX}""",
}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("async with session.begin():", "if amount:", ["transaction_removed"]),
        ("async with lock:", "if db:", ["lock_removed"]),
        ('await db.run("update', 'db.run("update', ["await_removed"]),
        # A new name for the parameter does not hide it.
        (
            "count(db: Db):\n    async with lock:\n        await db.run",
            "count(other: Db):\n    async with lock:\n        other.run",
            ["await_removed"],
        ),
        (OUTBOX, '    await db.run("insert into outbox")\n', ["error_handling_removed"]),
        # The transaction moved into a helper that this function calls.
        (MOVE, f"    await both(db, session)\n\nasync def both(db: Db, session):\n{MOVE}", []),
        # A single write does not need a transaction.
        (MOVE, '    await db.run("insert into debit values (1)")\n', []),
        # The result is kept, so it can still be awaited later.
        ('await db.run("update', 'done = db.run("update', []),
    ],
)
def test_lost_safeguards(old, new, expected):
    text = LEDGER["app/ledger.py"]
    assert text.count(old) == 1
    changed = {"app/ledger.py": text.replace(old, new)}
    assert rules(comparison(ledger=(LEDGER, changed))) == expected


def test_removed_cancellation():
    base = {
        "A.cs": "namespace D; public class A { public Task Go(CancellationToken t) { return x; } }"
    }
    head = {"A.cs": "namespace D; public class A { public Task Go() { return x; } }"}
    assert rules(comparison(api=(base, head))) == ["cancellation_removed"]


def test_an_interface_member_must_be_implemented():
    base = {
        "I.java": "package d; interface Store { void save(int a); }",
        "S.java": "package d; class Sql implements Store { public void save(int a) {} }",
    }
    head = {"I.java": "package d; interface Store { void save(int a); void close(); }"}
    assert rules(comparison(api=(base, head))) == ["member_unimplemented"]
    fixed = {
        **head,
        "S.java": "package d; class Sql implements Store "
        "{ public void save(int a) {} public void close() {} }",
    }
    assert rules(comparison(api=(base, fixed))) == []
    optional = {"I.java": base["I.java"].replace("}", "default void close() {} }")}
    assert rules(comparison(api=(base, optional))) == []


# --- tests --------------------------------------------------------------------------

CODE = {
    "app/price.py": "def price(n):\n    return n * 2\n",
    "tests/test_price.py": "from app.price import price\n"
    "def test_price():\n    assert price(1) == 2\n",
}


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (
            {"app/price.py": "def price(n):\n    return n * 3\n", "tests/test_price.py": None},
            ["tests_removed"],
        ),
        # The code did not change.
        ({"tests/test_price.py": None}, []),
        # The test moved to another file.
        (
            {
                "app/price.py": "def price(n):\n    return n * 3\n",
                "tests/test_price.py": None,
                "tests/unit/test_all.py": CODE["tests/test_price.py"],
            },
            [],
        ),
        # Another test still covers it.
        (
            {
                "app/price.py": "def price(n):\n    return n * 3\n",
                "tests/test_price.py": "from app.price import price\n"
                "def test_other():\n    assert price(2) == 6\n",
            },
            [],
        ),
    ],
)
def test_removed_tests(head, expected):
    assert rules(comparison(app=(CODE, head))) == expected


# --- messages and requests ------------------------------------------------------------

PUBLISHER = {
    "topics.ts": "export const Topics = { paid: 'pay.done' } as const;",
    "a.ts": "export interface Paid { id: string; total: number }\n"
    "export async function send(bus: Bus, paid: Paid) { await bus.publish('pay.done', paid); }",
}
CONSUMER = {
    "b.py": "from pydantic import BaseModel\n"
    "class Paid(BaseModel):\n    id: str\n    total: int\n    note: str | None = None\n"
    "@bus.subscribe('pay.done')\nasync def on_paid(event: Paid):\n    print(event.id)\n",
}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        # A validated model needs every required field, even one it never reads.
        ("total: number", "", ["message_field_missing"]),
        ("total: number", "total: string", ["message_type_conflict"]),
        ("total: number", "total: number; extra: string", []),
        ("'pay.done'", "'pay.completed'", ["topic_without_publisher"]),
        # The published value can no longer be described, so absence proves nothing.
        ("paid: Paid", "paid: any", []),
    ],
)
def test_messages_between_languages(old, new, expected):
    text = PUBLISHER["a.ts"]
    assert old in text
    changed = {"a.ts": text.replace(old, new)}
    assert rules(comparison(pay=(PUBLISHER, changed), mail=CONSUMER)) == expected


def test_a_problem_that_already_existed_is_not_reported_again():
    base = {**PUBLISHER, "a.ts": PUBLISHER["a.ts"].replace("total: number", "")}
    changed = {"a.ts": base["a.ts"].replace("async function send", "async function  send")}
    changed["c.ts"] = "export const more = 1;"
    assert rules(comparison(pay=(base, changed), mail=CONSUMER)) == []


@pytest.mark.parametrize(
    ("route", "expected"),
    [("/v2/items/:id", ["endpoint_removed"]), ("/items/:itemId", [])],
)
def test_requests_follow_the_route_and_not_its_parameter_names(route, expected):
    server = {"s.js": "app.get('/items/:id', (req, res) => res.send('x'));"}
    client = {"c.py": "def load(id):\n    return requests.get(f'{BASE}/items/{id}')\n"}
    head = {"s.js": server["s.js"].replace("/items/:id", route)}
    [*found] = comparison(api=(server, head), web=client).candidates()
    assert [item.rule for item in found] == expected
    # The host is configuration, so the link stays an indication.
    assert all(item.strength == "indicated" for item in found)

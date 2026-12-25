"""A model's claim counts only when the facts it points at really support it."""

import pytest

from turul.privacy.dossier import Check, ProposedHypothesis
from turul.review.evidence import Notebook
from turul.review.judge import Judge

from .graphs import comparison

DB = "class Db:\n    async def run(self, sql): pass\n"
ONE = '    await db.run("insert into debit values (1)")\n'
TWO = ONE + '    await db.run("insert into credit values (1)")\n'
HEAD = "import asyncio\nfrom app.db import Db\n\nlock = asyncio.Lock()\n\n"
CHECKOUT = """
async def checkout(db: Db):
    try:
        await debit(db)
    except Exception:
        await report(db)
"""
UNGUARDED = "\nasync def nightly(db: Db):\n    await debit(db)\n"
OTHERS = """
async def report(db: Db):
    try:
        await db.run("select 1")
    except Exception:
        print("failed")

async def unrelated(db: Db):
    print("nothing")
"""


def debit(body: str) -> str:
    return f"async def debit(db: Db):\n{body}"


def find(notebook: Notebook, source: str, name: str, side: str = "head") -> str:
    """The alias of an entity, described now if no dossier needed it so far."""
    compared = notebook.comparison
    world = compared.head if side == "head" else compared.base
    keys = world.graphs[source].entities
    [key] = [key for key in keys if key.rpartition("::")[2] == name]
    alias = notebook.entity(source, side, key)
    assert alias
    return alias


class Case:
    def __init__(self, before: str, after: str, rest: str = CHECKOUT + OTHERS, **more: str):
        extra = {f"{name.replace('__', '/')}.py": text for name, text in more.items()}
        base = {"app/db.py": DB, "app/pay.py": HEAD + debit(before) + rest, **extra}
        head = {"app/pay.py": HEAD + debit(after) + rest}
        compared = comparison(app=(base, head))
        self.notebook = Notebook(compared)
        self.plan = self.notebook.plan(compared.candidates())
        self.judge = Judge(self.notebook)

    def fact(self, name: str, side: str = "head") -> str:
        return find(self.notebook, "app", name, side)

    def links(self, origin: str) -> list[str]:
        return [
            fact.id
            for fact in self.notebook.facts.values()
            if fact.type == "link" and fact.origin == origin and fact.name
        ]

    def grounded(self, concern: str, *facts: str, focus: str = "tests") -> str | None:
        [sealed] = self.plan[focus]
        assert set(facts) <= {fact.id for fact in sealed.dossier.facts}
        return self.judge.anchor(
            sealed, ProposedHypothesis(concern=concern, severity="high", facts=list(facts))
        )

    def refuted(self, claim: str, cited: list[str], reason: str, *counter: str) -> bool:
        sealed = self.notebook._dossier("verify", "data", [], [*self.notebook.facts])
        check = Check(item="h1", verdict="refuted", reason=reason, counter_facts=list(counter))
        return self.judge.refutes(sealed, claim, cited, check)


# --- grounding ----------------------------------------------------------------------


def test_a_second_write_without_a_transaction_is_grounded():
    case = Case(ONE, TWO)
    function = case.fact("debit")
    links = case.links(function)
    assert len(links) == 2
    assert case.grounded("partial_write_possible", function, *links) == function
    # A single effect cannot be partial.
    assert case.grounded("partial_write_possible", function, links[1]) is None


def test_a_safeguard_that_is_visible_defeats_the_concern():
    inside = "    async with db.begin():\n" + TWO.replace("    await", "        await")
    case = Case(ONE, inside)
    function = case.fact("debit")
    assert case.grounded("partial_write_possible", function, *case.links(function)) is None
    handled = (
        "    try:\n" + TWO.replace("    await", "        await") + "    except E:\n        x()\n"
    )
    case = Case(ONE, handled)
    function = case.fact("debit")
    assert case.grounded("failure_unhandled", function, *case.links(function)) is None


STORE = """
class Store:
    _db: Db

    async def save(self, sql: Db):
        await self._db.run(sql)
"""


@pytest.mark.parametrize(
    ("edits", "added"),
    [
        ([("_db", "_connection")], 0),
        ([("sql", "statement")], 0),
        ([("_db", "_connection"), ("sql", "statement")], 0),
        # Another dependency under another name is another call.
        ([("_db: Db", "_audit: Audit"), ("self._db", "self._audit")], 1),
        ([("await self._db", "self._db")], 1),
        ([("self._db.run(sql)", "self._db.run(sql)\n        await self._db.run(sql)")], 1),
    ],
)
def test_a_new_name_does_not_make_a_call_new(edits, added):
    text = HEAD + STORE + "\nclass Audit:\n    async def run(self, sql): pass\n"
    after = text
    for old, new in edits:
        assert old in after
        after = after.replace(old, new)
    compared = comparison(app=({"app/db.py": DB, "app/store.py": text}, {"app/store.py": after}))
    [change] = [item for item in compared.deltas["app"].changes if item.entity.name == "save"]
    calls = [
        link for link in Notebook(compared).links("app", change) if link.reference.kind == "call"
    ]
    assert sum(link.change == "added" for link in calls) == added


def test_an_unchanged_fact_cannot_carry_a_problem():
    case = Case(ONE, TWO)
    assert case.grounded("behaviour_change_reaches_callers", case.fact("checkout")) is None


def test_facts_that_do_not_belong_together_are_not_an_argument():
    case = Case(ONE, TWO, tests__test_a="def test_a(): pass\n")
    function, other = case.fact("debit"), case.fact("unrelated")
    [sealed] = [case.notebook._dossier("review", "tests", [], [*case.notebook.facts])]
    claim = ProposedHypothesis(concern="change_untested", severity="high", facts=[function, other])
    assert case.judge.anchor(sealed, claim) is None
    alone = claim.model_copy(update={"facts": [function]})
    assert case.judge.anchor(sealed, alone) == function


def test_a_tested_function_is_not_untested():
    test = "from app.pay import debit\nasync def test_debit(db):\n    await debit(db)\n"
    case = Case(ONE, TWO, tests__test_pay=test)
    assert case.grounded("change_untested", case.fact("debit")) is None


@pytest.mark.parametrize(
    ("concern", "expected"),
    [
        ("behaviour_change_reaches_callers", True),
        ("failure_unhandled", True),
        ("unsafe_interleaving", True),
        ("change_untested", True),
        # Nothing here is an endpoint, a message or a second deployment.
        ("protection_weakened", False),
        ("contract_meaning_changed", False),
        ("rollout_order_matters", False),
    ],
)
def test_a_concern_must_suit_its_facts(concern, expected):
    case = Case(ONE, TWO)
    function = case.fact("debit")
    assert bool(case.grounded(concern, function, *case.links(function))) is expected


def test_a_function_that_nobody_calls_reaches_no_callers():
    case = Case(ONE, TWO, OTHERS)
    assert case.grounded("behaviour_change_reaches_callers", case.fact("debit")) is None


# --- refutations --------------------------------------------------------------------


def test_every_caller_must_handle_the_failure():
    case = Case(ONE, TWO)
    cited = [case.fact("debit"), *case.links(case.fact("debit"))]
    guard = case.fact("checkout")
    assert case.refuted("failure_unhandled", cited, "handled_elsewhere", guard)
    # It is the wrong safeguard for this problem.
    assert not case.refuted("partial_write_possible", cited, "handled_elsewhere", guard)

    case = Case(ONE, TWO, CHECKOUT + UNGUARDED + OTHERS)
    cited = [case.fact("debit"), *case.links(case.fact("debit"))]
    guard = case.fact("checkout")
    assert not case.refuted("failure_unhandled", cited, "handled_elsewhere", guard)


def test_a_safeguard_somewhere_else_in_the_code_refutes_nothing():
    case = Case(ONE, TWO, OTHERS)
    cited = [case.fact("debit")]
    assert not case.refuted("failure_unhandled", cited, "handled_elsewhere", case.fact("report"))


def test_a_helper_that_opens_the_transaction_refutes_a_partial_write():
    helper = "\nasync def both(db: Db):\n    async with db.begin():\n" + TWO.replace(
        "    await", "        await"
    )
    case = Case(ONE, TWO + "    await both(db)\n", helper + OTHERS)
    cited = [case.fact("debit")]
    assert case.refuted("partial_write_possible", cited, "handled_elsewhere", case.fact("both"))


def test_a_fact_cannot_refute_the_claim_that_cites_it():
    case = Case(ONE, TWO)
    cited = [case.fact("debit"), case.fact("checkout")]
    assert not case.refuted("failure_unhandled", cited, "handled_elsewhere", cited[1])


def test_a_problem_was_there_before_only_with_the_same_effects():
    three = TWO.replace("credit values (1)", "credit values (2)")
    case = Case(TWO, three)
    cited = [case.fact("debit")]
    before = case.fact("debit", "base")
    assert case.refuted("partial_write_possible", cited, "present_before", before)

    case = Case(ONE, TWO)
    cited, before = [case.fact("debit")], case.fact("debit", "base")
    assert not case.refuted("partial_write_possible", cited, "present_before", before)
    assert not case.refuted("change_untested", cited, "present_before", before)


def test_a_test_refutes_only_if_it_runs_the_code():
    tests = (
        "from app.pay import checkout, unrelated\n"
        "async def test_checkout(db):\n    await checkout(db)\n"
        "async def test_unrelated(db):\n    await unrelated(db)\n"
    )
    case = Case(ONE, TWO, tests__test_pay=tests)
    cited = [case.fact("debit")]
    good, other = case.fact("test_checkout"), case.fact("test_unrelated")
    assert case.refuted("tests_removed", cited, "covered_by_tests", good)
    assert not case.refuted("tests_removed", cited, "covered_by_tests", other)
    assert not case.refuted("tests_removed", cited, "covered_by_tests", case.fact("checkout"))
    assert not case.refuted("failure_unhandled", cited, "covered_by_tests", good)


@pytest.mark.parametrize(
    ("claim", "expected"),
    [("behaviour_change_reaches_callers", True), ("symbol_missing", False)],
)
def test_an_updated_consumer_never_refutes_a_rule(claim, expected):
    base = {
        "app/a.py": "def price(n):\n    return n\n",
        "app/b.py": "from app.a import price\ndef total(n):\n    return price(n)\n",
    }
    head = {path: text.replace("return ", "return 2 * ") for path, text in base.items()}
    compared = comparison(app=(base, head))
    notebook = Notebook(compared)
    notebook.plan(compared.candidates())
    price, total = find(notebook, "app", "price"), find(notebook, "app", "total")
    sealed = notebook._dossier("verify", "compatibility", [], [*notebook.facts])
    check = Check(item="h1", verdict="refuted", reason="consumer_updated", counter_facts=[total])
    assert Judge(notebook).refutes(sealed, claim, [price], check) is expected


JAVA = """
package d;
@RestController
class Items {{
    private final Store store;
    @GetMapping("/items")
    public String all() {{ return store.all(); }}
    {added}
}}
class Store {{
    @PreAuthorize("hasRole('x')")
    public String all() {{ return "a"; }}
    public String open() {{ return "b"; }}
}}
"""


@pytest.mark.parametrize(("callee", "expected"), [("all", True), ("open", False)])
def test_protection_in_the_called_service_refutes_a_missing_check(callee, expected):
    added = f'@PostMapping("/items")\n    public String make() {{ return store.{callee}(); }}'
    compared = comparison(
        api=({"I.java": JAVA.format(added="")}, {"I.java": JAVA.format(added=added)})
    )
    notebook = Notebook(compared)
    notebook.plan(compared.candidates())
    cited = find(notebook, "api", "Items.make.POST /items")
    counter = find(notebook, "api", f"Store.{callee}")
    sealed = notebook._dossier("verify", "security", [], [*notebook.facts])
    check = Check(
        item="h1", verdict="refuted", reason="protected_elsewhere", counter_facts=[counter]
    )
    judge = Judge(notebook)
    assert judge.refutes(sealed, "protection_weakened", [cited], check) is expected

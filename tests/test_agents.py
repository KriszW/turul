"""What coding agents get: what comes first, how it is cut, and what a session remembers."""

import json
from uuid import uuid4

import pytest

from tests.test_ask import NAMES, person, spot, thing
from turul.ask import agents as sessions
from turul.ask.agents import EACH, IDLE, Agents
from turul.ask.evidence import Clearing, Evidence
from turul.ask.pack import PATHS, Pack
from turul.contracts import (
    AgentLookup,
    Condition,
    ContextRequest,
    Found,
    Lookup,
    Source,
    SourceReport,
    SourceTable,
)
from turul.errors import Invalid
from turul.privacy import Shield

TASK = "Let customers cancel their order"
ILONA = thing("SHOP-12", "Reported by Ilona Varga", people=[person("Ilona Varga")])
MARCUS = thing("change 102", "Marcus Feld wrote it", people=[person("Marcus Feld")])


class Finder:
    """Finds what a test says for a lookup, by its tool and what it is about."""

    def __init__(self, answers=(), gaps=()):
        self.answers = dict(answers)
        self.asked = []
        self.gaps = [*gaps]
        self.known = SourceReport(sources=[], gaps=[])

    def run(self, lookups):
        return [self.alone(lookup) for lookup in lookups]

    def alone(self, lookup, pending=()):
        self.asked.append(lookup)
        found = self.answers.get((lookup.tool, lookup.about or lookup.reference))
        if isinstance(found, list):
            return Found(items=found)
        return found or Found(gaps=["there is no such thing here"], mistaken=True)

    def report(self):
        return self.known


class Desks:
    """Everybody has the same desk, and everything is done at once."""

    def __init__(self, desk):
        self.desk = desk

    def run(self, owner, profile, key, work, for_models=False):
        assert for_models
        return work(self.desk)


class Agent:
    def __init__(self, finder, **options):
        self.time = 0.0
        self.finder = finder
        self.agents = Agents(Desks(finder), NAMES, NAMES, clock=lambda: self.time, **options)
        self.session = uuid4()

    def request(self, owner="alice", profile="company", **values):
        return owner, {"profile": profile, "session": self.session} | values

    def context(self, task=TASK, **values):
        owner, values = self.request(task=task, **values)
        return self.agents.context(owner, ContextRequest(**values))

    def look(self, tool="open", most=40_000, of=None, **lookup):
        owner, values = self.request(**of or {}, most=most, lookup=Lookup(tool=tool, **lookup))
        return self.agents.look(owner, AgentLookup(**values))


def evidence(*items):
    shield = Shield(names=NAMES)
    found = Evidence(shield, Clearing(shield))
    [ids] = found.add([Found(items=[*items])], 1)
    return found, ids


def prepare(answers, task=TASK, gaps=()):
    """The places in their order, and what could not be read."""
    finder = Finder(answers, gaps)
    found, _ = evidence()
    ids, problems = Pack(finder, found, 1).prepare(task)
    return [found.item(name).place for name in ids], problems, finder


def file(place, text, **values):
    count = len(text.split("\n"))
    values = {"first": 1, "last": count, "total": count, "code": True} | values
    return thing(place, text, "orders", kind="file", **values)


# --- what comes first -------------------------------------------------------------------


def test_what_a_task_names_comes_first():
    task = "SHOP-7 cancel customers order"
    loud = thing("SHOP-1", "cancel customers order " * 20)
    answers = {("search", task): [loud], ("open", "SHOP-7"): [thing("SHOP-7", "The ledger")]}
    places, gaps, _ = prepare(answers, task)
    assert places == ["SHOP-7", "SHOP-1"] and gaps == []


def test_what_the_best_mail_talks_about_is_followed():
    mail = thing("mail 1", "Customers cannot cancel an order, see SHOP-12", "mail", kind="mail")
    other = thing("mail 2", "Lunch is at noon, see SHOP-99", "mail", kind="mail")
    answers = {("search", TASK): [mail, other], ("open", "SHOP-12"): [thing("SHOP-12", "No.")]}
    places, _, finder = prepare(answers)
    assert places[0] == "mail 1" and "SHOP-12" in places
    # What hardly fits is not followed.
    assert "SHOP-99" not in [item.reference for item in finder.asked]


def test_the_history_of_the_best_files_is_read():
    files = [file(f"src/{n}.py", f"cancel {n}") for n in range(PATHS + 2)]
    commit = thing("commit abc", "Only staff may cancel", "orders", kind="commit")
    places, _, finder = prepare({("search", TASK): files, ("history", "src/0.py"): [commit]})
    assert "commit abc" in places
    read = [item for item in finder.asked if item.tool == "history"]
    assert [item.reference for item in read] == [f"src/{n}.py" for n in range(PATHS)]
    assert {tuple(item.sources) for item in read} == {("orders",)}


def test_a_part_of_a_file_is_not_repeated():
    whole = file("docs/a.md", "one\ncancel\nthree")
    part = file("docs/a.md", "cancel", first=2, last=2, total=3)
    other = file("docs/b.md", "cancel")
    task = f"{TASK} (SHOP-1)"
    places, _, _ = prepare({("search", task): [part, other], ("open", "SHOP-1"): [whole]}, task)
    assert sorted(places) == ["docs/a.md", "docs/b.md"]


def test_what_is_broken_now_comes_before_what_works():
    task = "The orders are failing now"
    works = thing("Deployments-4", "Release 2.0.0", "logs", kind="deployment")
    broken = thing("Deployments-3", "Release 1.2.0", "logs", kind="deployment", problem=True)
    places, _, _ = prepare({("state", ""): [works, broken]}, task)
    assert places == ["Deployments-3", "Deployments-4"]


def test_only_what_could_not_be_read_is_a_gap():
    found = Found(items=[thing("SHOP-1", "See SHOP-404")], gaps=["mail: the server is down"])
    places, gaps, finder = prepare({("search", TASK): found}, gaps=["search: not indexed yet"])
    assert places == ["SHOP-1"]
    assert "SHOP-404" in [item.reference for item in finder.asked]
    assert gaps == ["mail: the server is down", "search: not indexed yet"]


def test_nothing_is_looked_up_twice():
    mail = thing("mail 1", "cancel the order, SHOP-12 and SHOP-12", "mail", kind="mail")
    ticket = thing("SHOP-12", "cancel the order, SHOP-12")
    _, _, finder = prepare({("search", TASK): [mail, ticket], ("open", "SHOP-12"): [ticket]})
    asked = [item.model_dump_json() for item in finder.asked]
    assert len(asked) == len(set(asked))


def test_there_can_be_nothing_to_know():
    assert prepare({})[:2] == ([], [])


# --- how much of it fits ------------------------------------------------------------------


def test_the_best_gets_the_room_and_the_rest_its_titles():
    many = [thing(f"T-{n}", f"{n} " + "word " * 300) for n in range(12)]
    found, ids = evidence(*many)
    seen = found.best(6_000, ids)
    assert [*seen.full] == ids[: len(seen.full)] and len(seen.full) >= 3
    stubs = [view for view in seen.views if view["id"] not in seen.full]
    assert stubs and all(view["left_out"] and "text" not in view for view in stubs)
    assert sum(len(json.dumps(view, default=str)) for view in stubs) < 6_000


def test_something_small_takes_the_room_that_something_large_does_not_need():
    large = [thing(f"T-{n}", "word " * 5_000) for n in range(3)]
    found, ids = evidence(*large, thing("T-4", "short"))
    assert [*found.best(5_000, ids).full] == ["e1", "e2", "e4"]


def test_a_long_file_is_cut_after_a_whole_line():
    text = "\n".join(f"line {n} " + "x" * 40 for n in range(1, 401))
    found, ids = evidence(file("src/a.py", text, first=101, last=500, total=900))
    [view] = found.best(3_000, ids).views
    lines = view["text"].text.split("\n")
    assert view["cut"] and view["first"] == 101 and view["last"] == 100 + len(lines)
    assert lines[-1] == text.split("\n")[len(lines) - 1] and len(lines) > 20


def test_the_end_of_a_log_is_what_matters():
    text = "\n".join([*(f"step {n} is fine" for n in range(900)), "error: lock on order_totals"])
    found, ids = evidence(thing("build 7", text, "logs", kind="build", first=1, last=901))
    [view] = found.best(2_000, ids).views
    assert view["text"].text.endswith("error: lock on order_totals")
    assert view["last"] == 901 and view["first"] == 902 - len(view["text"].text.split("\n"))


def test_one_huge_line_is_cut_as_well():
    found, ids = evidence(file("data.json", '{"quote": "\\"' + '\\"' * 40_000))
    [view] = found.best(2_000, ids).views
    assert view["cut"] and 200 <= len(view["text"].text) < 2_000


def test_an_id_never_gets_another_meaning():
    found, ids = evidence(*(thing(f"T-{n}", "word " * 100) for n in range(10)))
    [new] = found.add([Found(items=[thing("T-new", "word " * 100)])], 2)
    found.keep(6_000)
    assert found.item(new[0]).place == "T-new"
    assert found.item(ids[0]).place == "T-0"
    with pytest.raises(Invalid, match=f"no evidence {ids[-1]}"):
        found.order(spot(ids[-1]))
    [again] = found.add([Found(items=[thing("T-9", "word " * 100)])], 3)
    assert again == ["e12"]


# --- sessions -----------------------------------------------------------------------------


def test_an_agent_goes_on_with_the_tokens_and_ids_it_was_given():
    agent = Agent(Finder({("search", TASK): [ILONA, file("src/a.py", "cancel")]}))
    given = agent.context()
    ticket, code = (item.id for item in given.evidence)
    assert given.fresh and given.evidence[0].text == "Reported by <person:1>"
    agent.finder.answers["search", "mail of Ilona Varga"] = [MARCUS]
    agent.finder.answers["open", "SHOP-12"] = [ILONA]
    found = agent.look("search", about="mail of <person:1>")
    assert found.evidence[0].text == "<person:2> wrote it" and not found.fresh
    assert agent.look(reference=ticket).evidence[0].id == ticket
    agent.look("history", reference=code)
    assert agent.finder.asked[-1].reference == "src/a.py"
    agent.look(
        "rows", table="requests", filters=[Condition(field="n", op="is", value="<person:2>")]
    )
    assert agent.finder.asked[-1].filters[0].value == "Marcus Feld"
    agent.context("Ask <person:1> about it")
    assert agent.finder.asked[-1].about == "Ask Ilona Varga about it"


@pytest.mark.parametrize(
    ("lookup", "words"),
    [
        ({"tool": "search", "about": "mail of <person:4>"}, "nobody knows what <person:4>"),
        ({"reference": "e9"}, "there is no evidence e9"),
        ({"tool": "history", "reference": "e1"}, "not a file"),
        ({"reference": "SHOP-404"}, "no such thing"),
    ],
)
def test_what_a_session_does_not_know_is_explained(lookup, words):
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA]}))
    agent.look(reference="SHOP-12")
    asked = len(agent.finder.asked)
    found = agent.look(**lookup)
    assert found.evidence == [] and words in found.gaps[0]
    assert len(agent.finder.asked) == asked + (lookup.get("reference") == "SHOP-404")


def test_a_session_belongs_to_one_person_one_profile_and_one_agent():
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA], ("open", "change 102"): [MARCUS]}))
    agent.look(reference="SHOP-12")
    first = agent.session
    for other in ({"owner": "bob"}, {"profile": "backend"}, {"session": uuid4()}):
        found = agent.look(reference="e1", of=other)
        assert found.fresh and found.gaps == ["there is no evidence e1"]
        # The same token can stand for somebody else there.
        found = agent.look(reference="change 102", of=other)
        assert found.evidence[0].text == "<person:1> wrote it"
    assert agent.look(reference="e1", of={"session": first}).evidence[0].place == "SHOP-12"


def test_a_session_ends_when_it_is_not_used():
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA]}))
    agent.look(reference="SHOP-12")
    for _ in range(3):
        agent.time += IDLE - 1
        assert not agent.look(reference="e1").fresh
    agent.time += IDLE
    found = agent.look(reference="e1")
    assert found.fresh and found.gaps == ["there is no evidence e1"]


def test_changed_accounts_end_the_sessions_of_that_person_only():
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA]}))
    for owner in ("alice", "bob"):
        agent.look(reference="SHOP-12", of={"owner": owner})
    agent.agents.forget("alice")
    assert agent.look(reference="e1").fresh
    assert not agent.look(reference="e1", of={"owner": "bob"}).fresh


def test_the_session_that_was_not_used_for_longest_makes_room(monkeypatch):
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA]}))
    names = [uuid4() for _ in range(EACH + 1)]

    def fresh(name, owner="alice"):
        return agent.look(reference="SHOP-12", of={"session": name, "owner": owner}).fresh

    assert fresh(names[0], "bob") and all(fresh(name) for name in names[:EACH])
    assert not fresh(names[0])
    assert fresh(names[EACH])
    assert not fresh(names[0]) and not fresh(names[0], "bob") and fresh(names[1])
    monkeypatch.setattr(sessions, "ALL", 2)
    assert fresh(uuid4(), "carol") and len(agent.agents._sessions) == 2


def test_everything_in_an_answer_is_cleared():
    late = thing("mail 1", "zelmira called", "mail", people=[person("Zelmira Quortz", "zelmira")])
    found = Found(items=[late], gaps=["mail: zelmira@shop.example cannot be read"], cut=True)
    agent = Agent(Finder({("search", "zelmira"): found}))
    given = agent.look("search", about="zelmira")
    assert given.more and given.gaps == ["mail: <email:1> cannot be read"]
    assert given.evidence[0].text == "<person:1> called"
    assert "zelmira" not in given.model_dump_json().lower()
    # How the original is opened is for the person only.
    assert not hasattr(given.evidence[0], "open")


def test_what_people_wrote_about_a_source_is_cleared():
    table = SourceTable(
        name="requests", title="Ask ilona@mail.example", fields=["User"], timed=True
    )
    agent = Agent(Finder({("open", "SHOP-12"): [ILONA]}))
    agent.finder.known = SourceReport(
        sources=[
            Source(
                name="logs",
                kind="kusto",
                description="The logs of Ilona Varga",
                tools=["rows"],
                tables=[table],
            )
        ],
        gaps=["mail: ilona@mail.example is locked"],
    )
    agent.look(reference="SHOP-12")
    report = agent.agents.sources("alice", "company", agent.session)
    [source] = report.sources
    assert (source.name, source.description) == ("logs", "The logs of <person:1>")
    [shown] = source.tables
    assert (shown.name, shown.title, shown.fields) == ("requests", "Ask <email:1>", ["User"])
    assert shown.timed and report.gaps == ["mail: <email:1> is locked"]


def test_an_agent_says_how_much_it_can_read():
    many = [thing(f"T-{n}", "word " * 100, title=f"T-{n} " + "long " * 30) for n in range(40)]
    agent = Agent(Finder({("search", "word"): many}))
    given = agent.look("search", about="word", most=2_000)
    assert len(given.evidence) + len(given.left_out) + given.omitted == 40
    assert given.evidence and given.left_out and given.omitted
    assert len(given.model_dump_json()) < 8_000
    # It can still open what it only knows the title of.
    agent.finder.answers["open", given.left_out[0].place] = [many[1]]
    assert agent.look(reference=given.left_out[0].id).evidence

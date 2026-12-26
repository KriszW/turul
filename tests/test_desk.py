"""Looking things up in every system of a profile, through real adapters and PostgreSQL."""

import json
from datetime import timedelta

import pytest

from tests.conftest import needs_databases
from tests.world import World
from turul.ask.desk import LINKS, Desk
from turul.contracts import Lookup
from turul.errors import Unavailable
from turul.providers.sdk import iso
from turul.storage import Files

pytestmark = needs_databases


@pytest.fixture
def world(sim, tmp_path, database):
    return World(sim, tmp_path, database)


@pytest.fixture
def desk(world, database):
    def build(person="alice", profile="backend", without=(), **options):
        principal = world.link(person, without)
        session = world.gate.session(principal.owner, world.context)
        return Desk(session, world.context, profile, Files(database), **options)

    return build


def look(desk, tool, **values):
    return desk.look(Lookup(tool=tool, **values))


def places(found):
    return [(item.source, item.place) for item in found.items]


# --- what there is ----------------------------------------------------------------------


def test_every_source_says_what_it_can_do(desk):
    sources, gaps = desk().sources()
    tools = {source.name: source.tools for source in sources}
    assert gaps == []
    assert tools["orders"] == ["search", "files", "open", "related", "impact", "history"]
    assert tools["tickets"] == ["search", "open"]
    assert tools["builds"] == ["open", "state"]
    assert tools["cluster"] == ["open", "state", "rows"]
    # It only names documents of a repository that is listed already.
    assert "docs" not in tools
    tables = {table.name: table for source in sources for table in source.tables}
    assert tables["events"].fields[0] == "time" and "deployment/orders-api" in tables


def test_a_source_that_is_down_is_named_and_the_others_stay(world, desk):
    found = desk(profile="operations")
    world.sim.failures.append({"path": "/prometheus", "status": 503})
    sources, gaps = found.sources()
    assert [gap.partition(":")[0] for gap in gaps] == ["metrics"]
    assert {source.name: bool(source.tables) for source in sources}["logs"]


def test_models_are_not_offered_what_is_kept_from_them(world, desk):
    world.edit("providers/tickets.yaml", "kind: jira", "kind: jira\nmodels: false")
    world.edit("providers/ledger.yaml", "kind: gitlab", "kind: gitlab\nmodels: false")
    found = desk(for_models=True)
    assert not {"tickets", "ledger"} & {source.name for source in found.sources()[0]}
    assert "ledger" not in found.library.revisions
    assert look(found, "open", reference="SHOP-12").items == []
    hidden = look(found, "search", about="journal", sources=["ledger"])
    assert hidden.items == [] and "no such source" in hidden.gaps[0]
    assert "ledger" not in hidden.gaps[0]
    # The person still finds both.
    everything = desk()
    assert look(everything, "open", reference="SHOP-12").items
    assert look(everything, "search", about="journal", sources=["ledger"]).items


# --- search -----------------------------------------------------------------------------


def test_a_search_finds_code_documents_and_tickets(desk):
    found = look(desk(), "search", about="Why may only staff cancel an order?")
    assert found.gaps == []
    assert ("tickets", "SHOP-12") in places(found)
    assert ("orders", "docs/ordering.md") in places(found)
    ticket = next(item for item in found.items if item.place == "SHOP-12")
    assert ticket.kind == "work-item" and "Only staff may cancel" in ticket.text
    assert ticket.details["status"] == "In Progress"
    assert ticket.at and ticket.url and ticket.people
    document = next(item for item in found.items if item.place == "docs/ordering.md")
    assert not document.code and document.first >= 1 and document.total >= document.last


def test_the_best_ticket_is_found_with_its_remarks(world, desk):
    found = desk()
    question = "May old services still read customerId after the rename to buyer?"
    item = next(i for i in look(found, "search", about=question).items if i.place == "77")
    assert "both names" in item.text
    # Without the remarks there is still what the search itself found.
    world.sim.failures.append({"path": "/workItems/77", "status": 503})
    item = next(i for i in look(found, "search", about=question).items if i.place == "77")
    assert "everywhere" in item.text and "both names" not in item.text


def test_a_search_for_a_key_finds_the_thing_itself_first(world, desk):
    noted = b"# Notes\nThe shop has 15 parcels.\n"
    world.commit("orders", {"docs/later.md": b"# Later\nSHOP-15 waits.\n", "docs/n.md": noted})
    found = desk()
    answer = look(found, "search", about="SHOP-15")
    assert places(answer)[0] == ("tickets", "SHOP-15") and answer.gaps == []
    assert "Legal has to" in answer.items[0].text
    assert places(answer).count(("tickets", "SHOP-15")) == 1
    # Files that only have the word "shop" are not about it.
    files = [item.place for item in answer.items if item.kind == "file"]
    assert files == ["docs/later.md"]
    change = look(found, "search", about="What did change 102 do?", sources=["orders"])
    assert change.items[0].kind == "change"


def test_what_is_opened_next_to_a_search_is_not_read_twice(world, desk):
    found = desk()
    search, ticket = (
        Lookup(tool="search", about="SHOP-15"),
        Lookup(tool="open", reference="SHOP-15"),
    )
    together = found.run([search, ticket])
    assert [("tickets", "SHOP-15") in places(answer) for answer in together] == [False, True]
    assert ("tickets", "SHOP-15") in places(found.run([search])[0])


def test_a_key_that_nobody_knows_is_not_a_gap_and_one_that_cannot_be_read_is(world, desk):
    found = desk()
    assert look(found, "search", about="SHOP-9999").gaps == []
    assert places(look(found, "search", about="SHOP-15", sources=["shipping"])) == []
    assert ("tickets", "SHOP-7") not in places(
        look(found, "search", about="SHOP-7", since=iso(world.sim.at(30)))
    )
    world.sim.failures.append({"path": "/jira", "status": 503})
    answer = look(found, "search", about="SHOP-15")
    assert len(answer.gaps) == 1 and answer.gaps[0].startswith("tickets: ")


def test_accents_make_no_difference(world, desk):
    text = "A törlést csak munkatárs végezheti.\n"
    world.sim.company["tickets"]["SHOP-19"]["text"] = text
    written = "# Szabály\n" + "más sor\n" * 40 + text
    world.commit("orders", {"docs/torles.md": written.encode()})
    found = desk()
    for asked in ("Ki végezheti a törlést?", "ki vegezheti a torlest"):
        hits = places(look(found, "search", about=asked))
        assert ("orders", "docs/torles.md") in hits
        # Jira itself has to be asked with the accents.
        assert (("tickets", "SHOP-19") in hits) == ("ö" in asked)
        shown = look(found, "open", reference="docs/torles.md", about=asked)
        assert text.strip() in shown.items[0].text and shown.items[0].first > 30


def test_whatever_was_found_can_be_opened_again(desk):
    found = desk()
    for item in look(found, "search", about="cancel an order").items:
        again = found.look(item.open)
        assert places(again) == [(item.source, item.place)] and again.gaps == []
        assert item.kind != "file" or again.items[0].text == item.text


def test_a_search_can_be_narrowed_to_sources_and_times(world, desk):
    found = desk()
    only = look(found, "search", about="order", sources=["shipping"])
    assert {item.source for item in only.items} == {"shipping"}
    since = iso(world.sim.at(30))
    late = look(found, "search", about="order", sources=["tickets"], since=since)
    assert late.items and all(item.at >= world.sim.at(30) for item in late.items)
    assert "SHOP-7" not in [item.place for item in late.items]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"about": "the of a"}, "what to search for"),
        ({"about": "order", "sources": ["nowhere"]}, "no such source"),
        ({"about": "order", "since": "yesterday"}, "write times as"),
        ({"about": "order", "since": "1700000000"}, "write times as"),
        ({"about": "order", "since": "2026-02-01", "until": "2026-01-01"}, "must end after"),
    ],
)
def test_a_search_that_makes_no_sense_says_why(desk, values, reason):
    found = look(desk(), "search", **values)
    assert found.items == [] and reason in found.gaps[0]


def test_what_is_down_does_not_hide_what_was_found(world, desk):
    found = desk()
    world.sim.failures.append({"path": "/jira", "status": 503})
    answer = look(found, "search", about="cancel an order")
    assert {item.source for item in answer.items} >= {"orders"}
    assert len(answer.gaps) == 1 and answer.gaps[0].startswith("tickets: ")


def test_nobody_finds_what_they_may_not_see(world, desk):
    found = desk("bob", without=("ledger", "tickets"))
    assert {gap.partition(":")[0] for gap in found.gaps} >= {"storefront"}
    answer = look(found, "search", about="cancel an order journal storefront")
    assert not {"storefront", "ledger", "tickets"} & {item.source for item in answer.items}
    assert any("tickets" in gap for gap in answer.gaps)
    assert look(found, "open", reference="SHOP-12").items == []
    for tool in ("files", "history"):
        hidden = look(found, tool, about="*" if tool == "files" else "", sources=["storefront"])
        assert hidden.items == []


# --- files and open ---------------------------------------------------------------------


def test_files_are_listed_by_source(desk):
    found = look(desk(), "files", about="*.cs")
    (item,) = found.items
    assert (item.source, item.kind, item.columns) == ("orders", "files", ["path", "size"])
    assert "src/OrderStore.cs" in [row[0] for row in item.rows]
    assert look(desk(), "files", about="no-such-file").items == []
    assert look(desk(), "files").gaps == ["say which files to look for"]


def test_a_file_is_opened_by_its_path_or_its_end(world, desk):
    found = desk()
    for reference in ("src/OrderStore.cs", "OrderStore.cs", "SRC\\orderstore.cs"):
        (item,) = look(found, "open", reference=reference).items
        assert (item.source, item.place, item.first) == ("orders", "src/OrderStore.cs", 1)
        assert item.code and item.last == item.total
    (part,) = look(found, "open", reference="OrderStore.cs", first=2, last=3).items
    assert (part.first, part.last, part.cut) == (2, 3, True)
    assert part.text == "\n".join(item.text.split("\n")[1:3])
    beyond = look(found, "open", reference="OrderStore.cs", first=9999)
    assert beyond.items == [] and "lines" in beyond.gaps[0]


def test_a_name_that_several_files_have_lists_them(world, desk):
    world.commit("shipping", {"docs/ordering.md": b"# Shipping\n"})
    found = desk()
    listed = look(found, "open", reference="ordering.md")
    assert {item.source for item in listed.items} == {"orders", "shipping"}
    assert {item.kind for item in listed.items} == {"files"} and listed.gaps
    (item,) = look(found, "open", reference="ordering.md", sources=["shipping"]).items
    assert item.text == "# Shipping"


def test_a_file_is_opened_as_it_was(world, desk):
    before = world.repository("orders").branches["main"]
    world.commit("orders", {"docs/rule.md": b"New rule.\n"})
    old = world.repository("orders").branches["main"]
    world.commit("orders", {"docs/rule.md": b"Newer rule.\n", "secrets/x.pem": b"key\n"})
    late = world.repository("orders").branches["main"]
    found = desk()
    (item,) = look(found, "open", reference="docs/rule.md", revision=old).items
    assert item.text == "New rule." and item.open.revision == old
    (again,) = found.look(item.open).items
    assert again == item
    for reference, revision, reason in (
        ("docs/rule.md", before, "did not exist at that revision"),
        ("secrets/x.pem", late, "not visible to you"),
        ("docs/rule.md", "--help", "not a revision"),
    ):
        missing = look(found, "open", reference=reference, revision=revision, sources=["orders"])
        assert missing.items == [] and reason in missing.gaps[0]


def test_a_ticket_is_opened_with_what_was_said(desk):
    found = desk()
    (ticket,) = look(found, "open", reference="SHOP-12").items
    assert ticket.source == "tickets" and "forwarded her confirmation mail" in ticket.text
    (item,) = look(found, "open", reference="81").items
    assert item.source == "boards" and "four minutes" in item.text
    # It is in a project that nobody configured.
    assert look(found, "open", reference="90").items == []
    missing = look(found, "open", reference="SHOP-404")
    assert missing.items == [] and "not visible to you" in missing.gaps[0]


def test_a_ticket_that_nobody_could_be_asked_about_says_which_system_is_missing(world, desk):
    unlinked = look(desk(without=("tickets",)), "open", reference="SHOP-12")
    assert unlinked.items == [] and not unlinked.mistaken
    assert unlinked.gaps == ["link an account for 'tickets' first"]
    null = look(desk(), "open", reference="SHOP\0-12")
    assert null.items == [] and null.mistaken and "null character" in null.gaps[0]


def test_a_file_of_a_repository_that_nobody_could_read_says_which_one_is_missing(desk):
    path = Lookup(tool="open", reference="src/OrdersController.cs")
    unlinked = desk(without=("orders",)).alone(path)
    assert unlinked.items == [] and "not visible to you" in unlinked.gaps[0]
    assert "link an account for 'orders' first" in unlinked.gaps
    # What was found, and what cannot be asked for, has nothing to do with it.
    other = desk(without=("ledger",))
    assert other.alone(path).gaps == []
    (unknown,) = other.alone(path.model_copy(update={"sources": ["nowhere"]})).gaps
    assert "no such source" in unknown


def test_changes_and_commits_are_opened(world, desk):
    found = desk()
    (change,) = look(found, "open", reference="change 102", sources=["orders"]).items
    assert change.kind == "change" and "only staff may cancel" in change.text
    history = look(found, "history", about="transaction totals", sources=["orders"])
    commit = history.items[0]
    assert commit.kind == "commit" and "31 orders" in commit.text
    (opened,) = found.look(commit.open).items
    assert "src/OrderStore.cs" in opened.text
    assert look(found, "open", reference="commit 0000000").items == []


def test_the_end_of_a_log_is_shown_unless_something_else_is_asked(desk):
    found = desk()
    state = next(i for i in look(found, "state").items if i.title == "Orders 1.2.0 to Production")
    (whole,) = found.look(state.open).items
    assert whole.kind == "deployment" and whole.last == whole.total
    (some,) = look(found, "open", reference=state.place, about="lock").items
    assert "[line " in some.text and "lock" in some.text.casefold() and some.cut
    nothing = look(found, "open", reference=state.place, about="zebra")
    assert nothing.items == [] and "nothing in it matches" in nothing.gaps[0]


# --- relationships, history and state ---------------------------------------------------


def test_relationships_cross_repositories(desk):
    found = desk()
    answer = look(found, "related", about="OrderPlaced")
    assert answer.gaps == [] and len(answer.items) <= LINKS
    sources = {item.source for item in answer.items}
    assert {"orders", "notifications"} <= sources
    message = next(item for item in answer.items if item.details["link"] == "message")
    assert "sends" in message.title and message.details["from"].startswith("orders/")
    assert message.text and message.code
    assert found.look(message.open).items[0].place == message.place
    narrow = look(found, "related", about="OrderPlaced", sources=["search"])
    assert all("search" in json.dumps(item.details) for item in narrow.items)
    assert look(found, "related", about="NoSuchThing").items == []
    between = look(found, "related", sources=["ledger"])
    assert between.items and all("ledger" in json.dumps(i.details) for i in between.items)


def test_history_is_found_by_path_words_and_time(world, desk):
    found = desk()
    by_path = look(found, "history", reference="src/OrdersController.cs")
    assert {item.source for item in by_path.items} == {"orders"}
    assert any("sign-in" in item.text for item in by_path.items)
    times = [item.at for item in look(found, "history").items]
    assert times == sorted(times, reverse=True)
    late = look(found, "history", sources=["orders"], since=iso(world.sim.at(100)))
    assert late.items and all(item.at >= world.sim.at(100) for item in late.items)
    assert look(found, "history", about="zebra crossing").items == []
    unknown = look(found, "history", reference="src/Gone.cs")
    assert unknown.items == [] and "which source" in unknown.gaps[0]


def test_problems_come_first_in_how_things_are(desk):
    found = look(desk(), "state")
    assert found.items[0].kind in ("deployment", "build", "workload")
    assert {item.source for item in found.items} >= {"builds", "releases", "cluster"}
    assert not {"tickets", "docs"} & {item.source for item in found.items}
    assert "1.2.0" in " ".join(item.title for item in found.items[:4])
    nothing = look(desk(profile="rules-only"), "state")
    assert nothing.items == [] and "no source" in nothing.gaps[0]


def test_a_profile_does_not_need_a_repository(world, desk):
    listed = "[storefront, orders, tickets, pipelines]"
    world.edit("profiles/frontend.yaml", listed, "[handbook, tickets, suppliers]")
    found = desk(profile="frontend")
    sources, gaps = found.sources()
    assert [source.name for source in sources] == ["handbook", "tickets", "suppliers"]
    assert gaps == []
    assert not {"related", "impact", "history"} & {tool for s in sources for tool in s.tools}
    assert ("tickets", "SHOP-15") in places(look(found, "search", about="SHOP-15"))
    for tool, values in (
        ("related", {"about": "OrderPlaced"}),
        ("history", {"about": "cancel"}),
        ("impact", {"reference": "change 102"}),
    ):
        nothing = look(found, tool, **values)
        assert nothing.items == [] and nothing.mistaken
        assert nothing.gaps == ["there is no repository here"]
        named = look(desk(), tool, sources=["tickets"], **values)
        assert named.items == [] and named.gaps == ["none of these sources is a repository"]
    assert found.gaps == []


# --- rows -------------------------------------------------------------------------------


def test_rows_of_logs_are_filtered_and_can_be_shown_again(world, desk):
    found = desk()
    (logs,) = look(found, "rows", table="deployment/orders-api", about="timeout").items
    assert logs.source == "cluster" and logs.rows and logs.columns[0] == "time"
    assert all("Timeout" in row[-1] for row in logs.rows)
    assert found.look(logs.open).items[0].rows == logs.rows
    counted = look(
        found, "rows", table="deployment/orders-api", about="timeout", group=["pod"]
    ).items[0]
    assert counted.columns == ["pod", "count"]
    assert sum(row[1] for row in counted.rows) == len(logs.rows)
    has = [{"field": "message", "op": "has", "value": "8f77"}]
    assert len(look(found, "rows", table="deployment/orders-api", filters=has).items[0].rows) == 1


def test_a_table_has_to_exist_and_to_be_the_only_one(desk):
    found = desk(profile="operations")
    twice = look(found, "rows", table="requests")
    assert twice.items == [] and "logs, metrics" in twice.gaps[0]
    assert look(found, "rows", table="requests", sources=["logs"]).items[0].rows
    for values, reason in (
        ({}, "which table"),
        ({"table": "salaries"}, "no table with this name"),
        ({"table": "events", "group": ["colour"]}, "no field 'colour'"),
        ({"table": "events", "since": "2026-01-02", "until": "2026-01-01"}, "must end after"),
    ):
        wrong = look(found, "rows", **values)
        assert wrong.items == [] and reason in wrong.gaps[-1]


# --- stopping ---------------------------------------------------------------------------


def test_work_that_should_stop_stops(desk):
    class Stopped(Exception):
        pass

    state = {"stop": False}

    def alive():
        if state["stop"]:
            raise Stopped

    found = desk(alive=alive)
    assert found.run([]) == []
    first, second = found.run([Lookup(tool="search", about="order"), Lookup(tool="search")])
    assert first.items and second.gaps
    state["stop"] = True
    with pytest.raises(Stopped):
        found.run([Lookup(tool="search", about="order")])


def test_a_day_ends_with_the_day(world, desk):
    found = desk()
    day = world.sim.at(5).date().isoformat()
    until = look(found, "search", about="order cancellation", sources=["tickets"], until=day)
    assert "SHOP-12" in [item.place for item in until.items]
    before = (world.sim.at(5) - timedelta(days=1)).date().isoformat()
    until = look(found, "search", about="order cancellation", sources=["tickets"], until=before)
    assert "SHOP-12" not in [item.place for item in until.items]


def test_an_unknown_failure_is_not_hidden(world, desk, monkeypatch):
    found = desk()
    monkeypatch.setattr(found.library, "search", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        look(found, "search", about="order")

    def down(*arguments):
        raise Unavailable("the store is down")

    monkeypatch.setattr(found.library, "search", down)
    assert look(found, "search", about="order").gaps == ["the store is down"]

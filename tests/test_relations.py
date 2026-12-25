"""How services are connected, from stored text and real parser processes."""

import pytest

from tests.conftest import needs_databases
from tests.world import World
from turul.knowledge import relations as module
from turul.knowledge.library import Library
from turul.knowledge.relations import Relations
from turul.storage import Files

pytestmark = needs_databases


@pytest.fixture
def world(sim, tmp_path, database):
    return World(sim, tmp_path, database)


@pytest.fixture
def relations(world, database):
    def build(person="alice", profile="backend", **options):
        principal = world.link(person, **options)
        session = world.gate.session(principal.owner, world.context)
        files = Files(database)
        return Relations(Library(session, world.context, profile, files), files)

    return build


@pytest.fixture
def parsed(monkeypatch):
    """The files that were given to a parser."""
    found = []
    ask = module.Parsers.__call__

    def spy(self, files, settings):
        found.extend(path for path, _ in files)
        return ask(self, files, settings)

    monkeypatch.setattr(module.Parsers, "__call__", spy)
    return found


def shown(links):
    return [
        (
            link.kind,
            link.origin and f"{link.origin.source}:{link.origin.name}",
            link.target and f"{link.target.source}:{link.target.name}",
        )
        for link in links
    ]


def test_a_message_is_followed_to_everyone_who_receives_it(relations):
    found = relations()
    assert found.gaps == []
    sender = "orders:OrderService.PlaceAsync"
    expected = {
        ("message", sender, "ledger:on_order"),
        ("message", sender, "notifications:OrderListener.onOrder"),
        ("message", sender, "search:run"),
        ("message", sender, "shipping:start"),
    }
    by_topic = found.about("orders.placed")
    assert {*shown(by_topic)} == expected
    assert {link.quality for link in by_topic} == {"inferred"}
    # People ask for the type more often than for the topic.
    by_type = shown(found.about("OrderPlaced"))
    assert expected <= {*by_type} and ("definition", None, "orders:OrderPlaced") in by_type
    assert shown(found.about("order placed")) == by_type


def test_a_message_that_nobody_receives_is_shown_as_such(relations):
    assert ("message", "shipping:start", None) in shown(relations().about("shipping.labelled"))


def test_a_route_is_followed_from_the_page_to_the_handler(relations):
    found = relations()
    request = ("request", "storefront:loadOrder", "orders:GET /orders/{}")
    for wanted in ("/orders/42", "GET /orders/{id}", "get /orders/:id"):
        assert request in shown(found.about(wanted)), wanted
    assert request not in shown(found.about("POST /orders/42"))
    assert request in shown(found.about("OrdersController.Get"))


def test_callers_come_before_tests(relations):
    calls = [link for link in relations().about("CancelAsync") if link.kind == "call"]
    into = [link.origin.name for link in calls if link.target.name == "OrderService.CancelAsync"]
    assert into == [
        "OrdersController.Cancel",
        "OrderServiceTests.Cancelling_an_order_changes_its_status",
    ]


def test_links_point_at_the_lines_that_make_them(world, relations):
    link = relations().about("orders.placed")[0]
    for end in (link.origin, link.target):
        repository = world.repository(end.source)
        text = repository.commits[repository.branches["main"]][end.path].decode()
        assert "publish" in (line := text.split("\n")[end.first - 1].lower()) or (
            "subscribe" in line or "listener" in line
        )


def test_what_connects_repositories(relations):
    found = relations()
    pairs = {(link.origin.source, link.target.source) for link in found.between()}
    assert pairs == {
        *(("orders", name) for name in ("ledger", "notifications", "search", "shipping")),
        ("storefront", "orders"),
    }
    assert {link.kind for link in found.between("storefront")} == {"request"}
    assert found.between("no-such-source") == []


@pytest.mark.parametrize(
    "name", ["NoSuchThing", "", "  ", "...", "/no/such/route", "DELETE /orders"]
)
def test_unknown_names_have_no_links(relations, name):
    assert relations().about(name) == []


def test_only_changed_files_are_parsed_again(world, relations, parsed):
    relations()
    assert "src/OrderStore.cs" in parsed and "docs/ordering.md" not in parsed
    parsed.clear()
    first = relations().links
    assert parsed == []
    world.commit("orders", {"src/New.cs": b"class New { void Go(OrderStore s) { s.Drop(); } }"})
    assert {link.name for link in relations().links} > {link.name for link in first}
    assert parsed == ["src/New.cs"]


def test_a_new_parser_does_not_trust_old_results(relations, parsed, monkeypatch):
    relations()
    parsed.clear()
    monkeypatch.setattr(module, "parser_version", lambda: "next")
    relations()
    assert "src/OrderStore.cs" in parsed


def test_links_into_a_repository_nobody_may_see_stay_hidden(relations):
    relations()
    found = relations("bob", without=("ledger",))
    assert "ledger" not in repr(found.links) and "storefront" not in repr(found.links)
    assert ("request", "storefront:loadOrder", "orders:GET /orders/{}") not in shown(
        found.about("/orders/1")
    )


def test_a_file_that_cannot_be_parsed_is_a_gap(world, relations):
    world.commit("orders", {"src/Broken.cs": b"class {{{"})
    found = relations()
    assert found.gaps == ["orders: 1 file could not be parsed, so links may be missing"]
    assert found.about("orders.placed")


def test_settings_are_linked_to_the_code_that_reads_them(world, relations):
    world.commit("ledger", {"ledger/config.py": b"import os\nURL = os.environ['LEDGER_DB']\n"})
    found = relations().about("LEDGER_DB")
    assert [(link.kind, link.origin.path, link.origin.first) for link in found] == [
        ("setting", "ledger/config.py", 2)
    ]


def test_the_members_of_a_type_come_last(relations):
    kinds = [(link.kind, link.name) for link in relations().about("OrderPlaced")]
    first = kinds.index(("message", "orders.placed"))
    assert ("definition", "OrderPlaced") in kinds[:first]
    assert kinds.index(("definition", "OrderPlaced.OrderId")) > first
    assert kinds[-1][0] == "definition" and "." in kinds[-1][1]

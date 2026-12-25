"""Loading a review through real provider adapters against simulated hosts."""

import pytest

from tests.world import World
from turul.contracts import PendingFile, ReviewRequest
from turul.errors import Denied, Invalid, NotFound, Unavailable
from turul.review.collect import MAX_FILE, Collector, Contents, mentioned


@pytest.fixture
def world(sim, tmp_path):
    return World(sim, tmp_path)


def request(profile="backend", change=101, **values):
    values.setdefault("selection", {"change": change})
    return ReviewRequest.model_validate({"profile": profile, **values})


def collect(world, wanted, person="alice", contents=None, alive=lambda: None, link=True, **options):
    principal = world.link(person, **options) if link else world.person(person)
    session = world.gate.session(principal.owner, world.context)
    cache = contents or Contents()
    return Collector(session, world.context, principal.owner, cache, alive).collect(wanted)


def test_a_numbered_change_is_loaded_with_every_related_source(world):
    found = collect(world, request(tickets=["SHOP-12"]))
    assert found.title == "Rename the customer field on OrderPlaced"
    orders = found.pins[0]
    assert (orders.source, orders.role) == ("orders", "primary") and orders.base != orders.head
    assert len(found.pins) == 6 and all(pin.base == pin.head for pin in found.pins[1:])
    rules = {item.rule for item in found.comparison.candidates(found.facts)}
    assert rules == {"message_field_missing"}
    assert {change["status"] for change in found.changes} == {"modified"}
    assert {"orders", "shipping", "storefront", "ledger", "notifications", "search"} <= set(
        found.contributors
    )
    assert all("text" not in change for change in found.changes)


def test_related_changes_and_branches_can_be_chosen(world):
    chosen = request(related={"shipping": {"change": 7}, "ledger": {"head": "main"}})
    pins = {pin.source: pin for pin in collect(world, chosen).pins}
    assert pins["shipping"].base != pins["shipping"].head
    assert pins["ledger"].base == pins["ledger"].head


def test_two_revisions_are_compared_from_where_they_diverged(world):
    revisions = {"base": "main", "head": "change/102"}
    found = collect(world, request(selection=revisions, profile="rules-only"))
    assert [c.rule for c in found.comparison.candidates(found.facts)] == ["authorization_removed"]
    assert found.title == ""


def test_uncommitted_files_are_laid_over_the_head(world):
    head = world.repository("orders").branches["main"]
    source = world.repository("orders").commits[head]["src/OrdersController.cs"].decode()
    pending = [
        {"path": "src/OrdersController.cs", "text": source.replace("[Authorize]", "")},
        {"path": "tests/OrderServiceTests.cs", "text": None},
        {"path": "notes.txt", "text": "call Anna"},
    ]
    wanted = request("rules-only", selection={"base": "main", "head": "main"}, pending=pending)
    found = collect(world, wanted)
    assert found.pins[0].head.startswith(f"{head}+") and found.pins[0].base == head
    assert {c.rule for c in found.comparison.candidates(found.facts)} == {"authorization_removed"}
    before, after = found.comparison.pairs["orders"]
    assert before.files.keys() - after.files.keys() == {"tests/OrderServiceTests.cs"}
    assert {c["path"]: (c["status"], c["head"]) for c in found.changes} == {
        "src/OrdersController.cs": ("modified", {"pending": True}),
        "tests/OrderServiceTests.cs": ("removed", None),
        "notes.txt": ("added", {"pending": True}),
    }
    assert "Anna" not in repr(found.changes)


@pytest.mark.parametrize(
    "path", ["/etc/passwd", "../x.cs", "a/../b.cs", "a\\b.cs", "a\0.cs", "a//b"]
)
def test_uncommitted_paths_stay_inside_the_repository(path):
    with pytest.raises(ValueError):
        PendingFile(path=path, text="")


def test_what_cannot_be_analyzed_is_counted_and_named(world):
    files = {
        "src/Generated.cs": b"// " + b"x" * MAX_FILE,
        "src/Broken.cs": b"class {{{",
        "logo.png": b"\x89PNG",
        "vendor/Lib.cs": b"class Lib {}",
    }
    world.commit("orders", files, change=103)
    world.edit("profiles/rules-only.yaml", "source: orders", "source: orders\nexclude: [vendor/**]")
    found = collect(world, request("rules-only", 103))
    head = next(s for s in found.sources if (s.source, s.side) == ("orders", "head"))
    assert head.oversized == ["src/Generated.cs"] and head.unparsed == ["src/Broken.cs"]
    assert head.unsupported == 2  # docs/ordering.md and logo.png
    assert found.excluded == 1
    assert "logo.png" in [change["path"] for change in found.changes]


@pytest.mark.parametrize(
    ("wanted", "error"),
    [
        (request(profile="missing"), NotFound),
        (request(related={"search": {"head": "main"}}, profile="rules-only"), Invalid),
        (request(change=999), NotFound),
        (request(selection={"base": "main", "head": "no-such-branch"}), NotFound),
    ],
)
def test_requests_that_cannot_be_resolved_fail_clearly(world, wanted, error):
    with pytest.raises(error):
        collect(world, wanted)


def test_a_related_repository_without_access_fails_the_review(world):
    with pytest.raises(Denied, match="ledger"):
        collect(world, request(), without=("ledger",))


def test_a_repository_that_does_not_answer_fails_the_review(world):
    world.sim.failures.append({"path": "/gitlab", "status": 502, "times": 100})
    with pytest.raises(Unavailable, match=r"shipping|ledger|notifications"):
        collect(world, request())


def test_missing_context_is_a_gap_and_not_a_failure(world):
    world.sim.failures.append({"path": "/octopus", "status": 503, "times": 100})
    found = collect(world, request(tickets=["SHOP-12", "OTHER-1"]), without=("builds",))
    gaps = "\n".join(found.gaps)
    assert "link an account for 'builds' first" in gaps
    assert "releases: a provider answered with HTTP 503" in gaps
    assert "OTHER-1: no ticket provider of this profile knows it" in gaps
    assert not {"builds", "releases"} & set(found.contributors)
    assert {"tickets", "docs", "cluster"} <= set(found.contributors)
    assert {fact.provider for fact in found.facts} >= {"tickets", "docs", "cluster"}


def test_one_unknown_ticket_does_not_hide_the_others(world):
    found = collect(world, request(tickets=["SHOP-12", "SHOP-99999"]))
    assert [f.reference for f in found.facts if f.provider == "tickets"] == ["SHOP-12"]
    assert any(gap.startswith("SHOP-99999: tickets") for gap in found.gaps)


def test_ticket_keys_are_found_in_titles():
    assert mentioned("SHOP-12, AB#34: use UTF-8 (SHOP-12)") == ["SHOP-12", "34", "UTF-8"]
    assert mentioned("Tidy up") == []


def test_a_ticket_named_in_the_title_is_looked_up(world):
    world.repository("orders").changes[101].title = "SHOP-12 use UTF-8"
    found = collect(world, request())
    assert [f.reference for f in found.facts if f.provider == "tickets"] == ["SHOP-12"]
    assert not any("UTF-8" in gap for gap in found.gaps)


def blobs(world):
    return [r for r in world.sim.requests if "/blobs/" in str(r)]


def test_file_contents_are_reused_by_the_same_person_only(world):
    contents = Contents()
    world.grant("alice", "carol")
    collect(world, request("rules-only"), contents=contents)
    first = len(blobs(world))
    assert first
    collect(world, request("rules-only"), contents=contents)
    assert len(blobs(world)) == first
    with pytest.raises(Denied):
        collect(world, request("rules-only"), "carol", contents, link=False)


def test_the_cache_forgets_the_oldest_content_first():
    contents = Contents(limit=10)
    contents.put(("a",), b"1234")
    contents.put(("b",), b"1234")
    assert contents.get(("a",))
    contents.put(("c",), b"1234")
    contents.put(("d",), b"x" * 11)
    assert contents.get(("b",)) is None and contents.get(("d",)) is None
    assert contents.get(("a",)) and contents.get(("c",))


def test_cancelling_stops_before_more_is_read(world):
    class Stop(Exception):
        pass

    def alive():
        if blobs(world):
            raise Stop

    with pytest.raises(Stop):
        collect(world, request(), alive=alive)
    assert len(blobs(world)) < 30

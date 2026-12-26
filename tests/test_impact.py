"""What a change breaks in other repositories, through real adapters and PostgreSQL."""

import pytest

from tests.conftest import needs_databases
from tests.world import World
from turul.ask.desk import Desk
from turul.contracts import Lookup, PendingFile
from turul.knowledge.library import MAX_FILE
from turul.storage import Files

pytestmark = needs_databases
CONTROLLER = "src/OrdersController.cs"
EVENT = "src/Contracts/OrderPlaced.cs"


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


def compare(desk, reference, pending=None, **values):
    files = [PendingFile(path=path, text=text) for path, text in (pending or {}).items()]
    return desk.alone(Lookup(tool="impact", reference=reference, **values), files)


def problems(found):
    return {(i.details["rule"], i.source) for i in found.items if i.kind == "impact"}


def rows(found):
    return {row[0]: row[1:] for row in found.items[0].rows}


def diffs(found):
    return {item.place: item for item in found.items if item.kind == "diff"}


def main(world, name="orders"):
    """The files of the default branch."""
    repository = world.repository(name)
    return repository.commits[repository.branches["main"]]


def push(world, change, files):
    """Make these all the files that a change has."""
    repository = world.repository("orders")
    head = repository.commit(files, "Tidy", repository.changes[change].head)
    repository.branches[f"change/{change}"] = repository.changes[change].head = head


# --- what it finds ----------------------------------------------------------------------


def test_a_renamed_field_is_followed_into_every_repository(desk):
    found = compare(desk(), "change 101")
    assert found.gaps == [] and not found.cut and not found.mistaken
    summary = found.items[0]
    assert summary.kind == "comparison" and summary.place == "change 101"
    assert summary.title.endswith("in orders: Rename the customer field on OrderPlaced")
    assert summary.details == {"files": 1, "changes": 2, "proven": 2, "indicated": 0}
    assert summary.also[0] == "orders" and {"ledger", "shipping"} <= {*summary.also}
    happened, place, users = rows(found)["OrderPlaced.CustomerId"]
    assert happened == "renamed to OrderPlaced.BuyerId" and place == f"orders/{EVENT}:3"
    # Everybody receives the message, but not everybody reads this field.
    assert "shipping" in users and "notifications" in users and "ledger" not in users
    assert "ledger" in rows(found)["OrderPlaced"][2]
    assert problems(found) == {
        ("message_field_missing", "shipping"),
        ("message_field_missing", "notifications"),
    }
    broken = next(item for item in found.items if item.source == "shipping")
    assert broken.details["certainty"] == "proven" and broken.details["severity"] == "high"
    assert "event.customerId" in broken.text and "How to check: " in broken.text
    lines = diffs(found)[EVENT].text.split("\n")
    assert [line[0] for line in lines if "OrderPlaced(" in line] == ["-", "+"]


def test_a_problem_and_the_change_can_be_opened_again(desk):
    found = desk()
    first = compare(found, "101")
    broken = next(item for item in first.items if item.source == "shipping")
    [opened] = found.look(broken.open).items
    assert opened.place == broken.place and "event.customerId" in opened.text
    assert found.alone(first.items[0].open) == first
    after = found.look(diffs(first)[EVENT].open).items[0]
    assert "BuyerId" in after.text and "CustomerId" not in after.text


def test_a_lost_authorization_is_found_by_number_branch_and_commit(world, desk):
    found = desk(profile="rules-only")
    head = world.repository("orders").changes[102].head
    expected = {("authorization_removed", "orders")}
    for reference in ("change 102", "change/102", f"commit {head}", head):
        assert problems(compare(found, reference)) == expected, reference
    # A branch can move, so what is said is about the commit.
    assert compare(found, "change/102").items[0].place == f"commit {head}"
    [row] = rows(compare(found, "102")).values()
    assert "without authorization" in row[0]


def test_changes_that_go_together_are_compared_together(desk):
    found = compare(desk(), "change 101 in orders, change 7 in shipping")
    broken = [item for item in found.items if item.kind == "impact"]
    after = {item.source: item.text for item in broken}
    assert "still happens when all of these" in after["notifications"]
    shipping = [item.text for item in broken if item.source == "shipping"]
    assert len(shipping) == 2
    assert all("Once all of them are deployed, it is gone." in text for text in shipping)
    assert any("while only orders has its change" in text for text in shipping)
    assert {item.source for item in found.items if item.kind == "diff"} == {"orders", "shipping"}


def test_a_new_setting_is_compared_with_what_runs(world, desk):
    found = compare(desk(), "change 104")
    assert problems(found) == {("config_missing", "orders")}
    assert "PAYMENTS_URL" in "".join(item.title for item in found.items)
    # Without the running workload nobody can know.
    unknown = compare(desk(profile="rules-only"), "change 104")
    assert problems(unknown) == set() and unknown.gaps == []
    world.sim.failures.append({"path": "/kubernetes", "status": 503, "times": 100})
    unsure = compare(desk(), "change 104")
    assert problems(unsure) == set()
    assert any(gap.startswith("cluster: ") for gap in unsure.gaps)


def test_a_change_that_breaks_nothing_says_what_that_means(desk):
    found = compare(desk(), "change 103")
    assert problems(found) == set() and found.gaps == []
    assert "Nothing was found that this breaks." in found.items[0].text
    assert "does not prove that the change is safe" in found.items[0].text
    assert diffs(found)


def test_what_is_merged_needs_a_revision_to_compare_with(world, desk):
    before = world.repository("orders").branches["main"]
    source = main(world)[CONTROLLER].replace(b"[Authorize]", b"")
    later = world.commit("orders", {CONTROLLER: source})
    found = desk(profile="rules-only")
    for reference in ("main in orders", f"commit {later}"):
        answer = compare(found, reference)
        assert answer.mistaken and answer.items == []
        assert "nothing that is not in the default branch already" in answer.gaps[0]
    chosen = compare(found, f"commit {later}", revision=before)
    assert ("authorization_removed", "orders") in problems(chosen)
    assert chosen.items[0].open.revision == before
    same = compare(found, "main in orders", revision=later)
    assert f"nothing that is not in {later} already" in same.gaps[0]


def test_moved_and_deleted_files_are_told_apart(world, desk):
    old = main(world)
    kept = {path: data for path, data in old.items() if path != "docs/ordering.md"}
    push(world, 103, kept | {"docs/guide.md": old["docs/ordering.md"]})
    found = compare(desk(profile="rules-only"), "change 103")
    assert rows(found)["docs/guide.md"][0] == "moved from docs/ordering.md"
    assert "docs/ordering.md" not in rows(found) and diffs(found) == {}
    removed = diffs(compare(desk(), "change 106"))["tests/OrderServiceTests.cs"]
    assert {line[0] for line in removed.text.split("\n")[1:]} == {"-"}
    # It is only there before the change.
    [opened] = desk().look(removed.open).items
    assert "Placing_an_order" in opened.text


# --- uncommitted work -------------------------------------------------------------------


def test_uncommitted_files_are_laid_over_the_commit(world, desk, database):
    now = main(world)
    pending = {
        CONTROLLER: now[CONTROLLER].decode().replace("[Authorize]", ""),
        "tests/OrderServiceTests.cs": None,
        "notes.txt": "call Anna",
        # Nothing is different here.
        EVENT: now[EVENT].decode(),
    }
    found = compare(desk(profile="rules-only"), "main in orders", pending)
    assert ("authorization_removed", "orders") in problems(found)
    revision = world.repository("orders").branches["main"]
    assert found.items[0].title == f"Impact of uncommitted work on commit {revision} in orders"
    assert f"with uncommitted work\n  on top of {revision[:12]}, 3 files" in found.items[0].text
    assert {place: item.details["change"] for place, item in diffs(found).items()} == {
        CONTROLLER: "changed",
        "tests/OrderServiceTests.cs": "removed",
        "notes.txt": "added",
    }
    assert diffs(found)["notes.txt"].text == "@@ -0,0 +1 @@\n+call Anna"
    # What is only on somebody's computer is not kept, and changes no other comparison.
    with database.connection() as connection:
        stored = connection.execute("select path, body from files").fetchall()
    assert "notes.txt" not in {row["path"] for row in stored}
    assert not [row for row in stored if row["body"] == pending[CONTROLLER]]
    assert problems(compare(desk(profile="rules-only"), "change 103")) == set()


def test_uncommitted_files_can_go_on_top_of_a_change(world, desk):
    text = main(world)[CONTROLLER].decode()
    found = desk(profile="rules-only")
    # The author has put back what the change took away, and has not committed it.
    repaired = compare(found, "change 102", {CONTROLLER: text})
    assert problems(repaired) == set()
    assert "and what is not in it, 0 files changed" in repaired.items[0].text
    assert problems(compare(found, "change 102")) == {("authorization_removed", "orders")}


def test_uncommitted_files_that_a_profile_leaves_out_are_left_out(world, desk):
    world.edit("profiles/rules-only.yaml", "providers:", "exclude: [vendor/**]\nproviders:")
    pending = {"vendor/Lib.cs": "class Lib {}", "src/New.cs": "class New {}"}
    found = compare(desk(profile="rules-only"), "main in orders", pending)
    assert set(diffs(found)) == {"src/New.cs"} and "New" in rows(found)


# --- what cannot be compared ------------------------------------------------------------


def test_files_that_cannot_be_read_are_named_and_break_nothing(world, desk):
    files = {
        "src/Generated.cs": b"// " + b"x" * MAX_FILE,
        "src/OrderStore.cs": b"class {{{",
        "logo.png": b"\x89PNG\0",
        "vendor/Lib.cs": b"class Lib {}",
    }
    world.commit("orders", files, change=103)
    world.edit("profiles/rules-only.yaml", "providers:", "exclude: [vendor/**]\nproviders:")
    found = compare(desk(profile="rules-only"), "change 103")
    said = "\n".join(found.gaps)
    assert "src/Generated.cs is too large or not text" in said
    assert "src/OrderStore.cs could not be parsed" in said
    # Half of a file is not a file from which everything was removed.
    assert problems(found) == set()
    assert "but it could not be parsed" in rows(found)["src/OrderStore.cs"][0]
    assert "logo.png" in rows(found) and "logo.png" not in diffs(found)
    assert "vendor" not in found.model_dump_json()


def test_what_does_not_exist_is_not_found(desk):
    found = desk()
    for reference in ("change 999", "no-such-branch", "commit 1a2b3c4"):
        answer = compare(found, reference)
        assert answer.items == [] and answer.mistaken, reference
        name = reference if " " in reference else f"branch {reference}"
        assert answer.gaps == [f"{name} is not here, or not visible to you"]


@pytest.mark.parametrize(
    ("reference", "said"),
    [
        ("change 101 in nowhere", "no such source"),
        ("change 101 in tickets", "none of these sources is a repository"),
        ("change 999 in orders", "change 999 is not here"),
        ("main", "several sources have branch main"),
        ("change 101, change 102", "only one change for each source"),
    ],
)
def test_references_that_are_not_clear_are_refused(desk, reference, said):
    [answer] = desk().run([Lookup(tool="impact", reference=reference)])
    assert answer.mistaken and answer.items == [] and said in " ".join(answer.gaps)


def test_a_repository_without_access_is_a_gap(desk):
    found = compare(desk(without=("shipping",)), "change 101")
    assert problems(found) == {("message_field_missing", "notifications")}
    assert any("link an account for 'shipping' first" in gap for gap in found.gaps)
    assert "shipping" not in found.items[0].text
    # Nobody learns from it whether a change exists that they cannot see.
    hidden = compare(desk("bob", without=("orders",)), "change 101 in orders")
    assert hidden.items == [] and "'orders'" in " ".join(hidden.gaps)


def test_a_repository_that_does_not_answer_is_a_gap(world, desk):
    world.sim.failures.append({"path": "/gitlab", "status": 502, "times": 1000})
    found = compare(desk(), "change 101 in orders")
    assert found.items[0].place == "change 101"
    assert {gap.partition(":")[0] for gap in found.gaps} >= {"ledger", "shipping"}
    away = compare(desk(), "change 7 in shipping")
    assert away.items == [] and not away.mistaken
    assert any(gap.startswith("shipping: ") for gap in away.gaps)


def test_a_comparison_can_be_stopped(world, desk):
    class Stop(Exception):
        pass

    def alive():
        if is_over:
            raise Stop

    is_over = False
    found = desk(alive=alive)
    is_over = True
    with pytest.raises(Stop):
        compare(found, "change 101")


def test_a_repository_that_is_not_for_models_is_not_compared(world, desk):
    world.edit("providers/shipping.yaml", "kind: gitlab", "kind: gitlab\nmodels: false")
    found = compare(desk(for_models=True), "change 101")
    assert problems(found) == {("message_field_missing", "notifications")}
    assert "shipping" not in found.model_dump_json()
    assert ("message_field_missing", "shipping") in problems(compare(desk(), "change 101"))

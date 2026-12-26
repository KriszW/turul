"""Finding and opening what a person can read, through real adapters and PostgreSQL."""

import pytest

from tests.conftest import needs_databases
from tests.world import World
from turul.errors import Denied, Invalid, NotFound
from turul.knowledge.library import MAX_FILE, Library, decoded, exact
from turul.storage import Files

pytestmark = needs_databases


@pytest.fixture
def world(sim, tmp_path, database):
    return World(sim, tmp_path, database)


@pytest.fixture
def library(world, database):
    def build(person="alice", profile="backend", alive=lambda: None, **options):
        principal = world.link(person, **options)
        session = world.gate.session(principal.owner, world.context)
        return Library(session, world.context, profile, Files(database), alive)

    return build


def places(found):
    return [(item.source, item.path) for item in found]


def content_requests(world, since=0):
    """Requests that carried the content of a file."""
    return [r.path for r in world.sim.requests[since:] if "/blobs/" in r.path]


def test_a_question_finds_passages_in_every_repository(library):
    found = library()
    assert found.gaps == []
    assert set(found.contributors) == {
        *("orders", "shipping", "storefront", "ledger", "notifications", "search"),
    }
    sources = {item.source for item in found.search("Who handles OrderPlaced?", most=30)}
    assert {"orders", "notifications"} <= sources
    top = found.search("ordering document")[0]
    assert (top.source, top.path) == ("orders", "docs/ordering.md")
    assert top.text and top.first == 1 and top.revision == found.revisions["orders"]


def test_only_new_content_is_read(world, library):
    library()
    assert content_requests(world)
    before = len(world.sim.requests)
    library()
    assert content_requests(world, before) == []
    world.commit("orders", {"docs/refunds.md": b"# Refunds\nPaid within 5 days.\n"})
    before = len(world.sim.requests)
    found = library()
    assert len(content_requests(world, before)) == 1
    assert places(found.search("When are refunds paid?"))[0] == ("orders", "docs/refunds.md")


def test_replaced_and_deleted_content_is_no_longer_found(world, library):
    world.commit("orders", {"docs/refunds.md": b"Paid within ninety days.\n"})
    assert library().search("ninety")
    world.commit("orders", {"docs/refunds.md": b"Paid within five days.\n"})
    found = library()
    assert found.search("ninety") == [] and found.search('"ninety"') == []
    assert found.search("five days")
    repository = world.repository("orders")
    files = {**repository.commits[repository.branches["main"]]}
    del files["docs/refunds.md"]
    repository.branches["main"] = repository.commit(files, "main")
    found = library()
    assert found.search("five days") == []
    with pytest.raises(NotFound):
        found.open("orders", "docs/refunds.md")


def test_nobody_finds_what_they_cannot_list(world, library):
    world.commit("ledger", {"ledger/secret_plan.py": b"MERGER = 'falcon'\n"})
    assert places(library().search("falcon merger")) == [("ledger", "ledger/secret_plan.py")]
    # The text is stored now, and Bob has every account except this one.
    found = library("bob", without=("ledger",))
    assert found.gaps == [
        "storefront: your account cannot see it, or its default branch is gone",
        "link an account for 'ledger' first",
    ]
    assert not {"ledger", "storefront"} & set(found.contributors)
    assert found.search("falcon merger") == [] and found.search('"falcon"') == []
    assert found.find("secret_plan") == []
    with pytest.raises(NotFound):
        found.open("ledger", "ledger/secret_plan.py")


def test_exact_text_beats_scattered_words(world, library):
    world.commit(
        "orders",
        {
            "src/A.cs": b"// order order placed placed order placed\n",
            "src/B.cs": b'const string Topic = "order.placed.v2";\n',
        },
    )
    found = library().search("What uses order.placed.v2?")
    assert places(found)[0] == ("orders", "src/B.cs")


def test_sources_and_file_names_narrow_a_search(library):
    found = library()
    assert {item.source for item in found.search("order", ["shipping"])} == {"shipping"}
    assert [doc.entry.path for doc in found.find("ORDERPLACED", ["orders"])] == [
        "src/Contracts/OrderPlaced.cs"
    ]
    assert {doc.source for doc in found.find("**/*.tsx")} == {"storefront"}
    assert found.find("no-such-file") == []
    with pytest.raises(Invalid):
        found.find(" ")


def test_a_long_file_does_not_crowd_out_others(world, library):
    world.commit("orders", {"src/Refunds.cs": b"// refund\n" * 1000, "docs/r.md": b"One refund.\n"})
    found = places(library().search("refund", most=10))
    assert found.count(("orders", "src/Refunds.cs")) == 3 and ("orders", "docs/r.md") in found


def test_lines_are_opened_as_they_are(world, library):
    world.commit("orders", {"a.txt": "one\r\ntwo ő\r\nthree\r\n".encode()})
    found = library()
    assert found.open("orders", "a.txt").text == "one\ntwo ő\nthree"
    part = found.open("orders", "a.txt", 2, 99)
    assert (part.first, part.last, part.text) == (2, 3, "two ő\nthree")
    for first, last in ((0, 1), (4, 5), (3, 2)):
        with pytest.raises(Invalid, match="3 lines"):
            found.open("orders", "a.txt", first, last)
    with pytest.raises(NotFound):
        found.open("orders", "../a.txt")


def test_files_made_for_secrets_are_never_read(world, library):
    paths = [".env", "deploy/.env.production", "certs/server.pem", "id_rsa", "infra/x.tfstate"]
    world.commit("orders", {path: b"hunter2-password\n" for path in paths})
    found = library()
    assert found.search("hunter2 password") == []
    for path in paths:
        assert found.find(path) == []
        with pytest.raises(NotFound):
            found.open("orders", path)


def test_generated_binary_and_large_files_are_not_searched(world, library):
    world.commit(
        "orders",
        {
            "package-lock.json": b'{"zebra": 1}\n',
            "logo.png": b"zebra",
            "raw.txt": b"zebra\0zebra",
            "huge.txt": b"zebra " * MAX_FILE,
        },
    )
    found = library()
    assert found.gaps == [] and found.search("zebra") == []
    assert found.open("orders", "package-lock.json").text == '{"zebra": 1}'
    for path in ("raw.txt", "huge.txt"):
        with pytest.raises(Invalid, match="not text or is too large"):
            found.open("orders", path)


def test_one_very_long_line_can_be_stored_and_found(world, library):
    line = " ".join(f"word{number}" for number in range(90_000))
    world.commit("orders", {"data.json": line.encode()})
    found = library()
    assert found.gaps == [] and places(found.search("word7")) == [("orders", "data.json")]


def test_a_profile_decides_what_is_looked_at(world, library):
    world.commit("orders", {"legacy/old.cs": b"// zebra\n", "docs/z.md": b"zebra\n"})
    world.edit("profiles/backend.yaml", "providers:", "exclude: [legacy/**]\nproviders:")
    found = library()
    assert places(found.search("zebra")) == [("orders", "docs/z.md")]
    assert found.find("legacy", ["orders"]) == []


@pytest.mark.parametrize("listed_as", ["storefront, docs", "docs, storefront"])
def test_a_source_behind_documents_is_limited_to_them(world, library, listed_as):
    world.edit("profiles/frontend.yaml", "storefront, orders", listed_as)
    found = library(profile="frontend")
    listed = {path for source, path in found.documents if source == "orders"}
    assert listed == {"docs/ordering.md"}
    assert {"orders", "storefront"} == set(found.contributors)


@pytest.mark.parametrize("listed_as", ["orders, docs", "docs, orders"])
def test_a_listed_source_is_read_completely(world, library, listed_as):
    world.edit("profiles/frontend.yaml", "storefront, orders", listed_as)
    listed = {path for source, path in library(profile="frontend").documents if source == "orders"}
    assert {"docs/ordering.md", "src/OrderStore.cs"} <= listed


def test_documents_outside_repositories_are_found_the_same_way(world, library):
    found = library(profile="operations")
    assert found.gaps == [] and "handbook" in found.contributors
    top = found.search("What do we do when orders time out?")[0]
    assert (top.source, top.path) == ("handbook", "On-call handbook.md")
    assert "End that session first" in top.text
    assert "lock on order_totals" in found.open("handbook", "On-call handbook.md").text


def test_a_document_is_read_again_only_after_an_edit(world, library):
    def reads(since=0):
        return {
            r.path.split("/")[4].split("~")[0]
            for r in world.sim.requests[since:]
            if ("/notion/v1/blocks/" in r.path)
        }

    library(profile="operations")
    assert reads() == {"page-ordering", "page-oncall"}
    before = len(world.sim.requests)
    library(profile="operations")
    assert reads(before) == set()
    page = world.sim.company["pages"]["page-oncall"]
    page |= {"title": "Night shifts", "ago": 10, "blocks": [{"text": "Call the zebra team."}]}
    before = len(world.sim.requests)
    found = library(profile="operations")
    assert reads(before) == {"page-oncall"}
    assert places(found.search("zebra")) == [("handbook", "Night shifts.md")]
    assert found.search("Which session holds a lock?", ["handbook"]) == []
    assert found.find("On-call handbook") == []


def test_documents_somebody_cannot_see_stay_hidden(world, library):
    assert library(profile="operations").search("lock", ["handbook"])
    world.sim.denied.add(("bob", "notion"))
    found = library("bob", profile="operations")
    assert [gap for gap in found.gaps if gap.startswith("handbook")] == [
        "handbook: the linked account cannot access this provider resource"
    ]
    assert "handbook" not in found.contributors and found.search("lock", ["handbook"]) == []
    with pytest.raises(NotFound):
        found.open("handbook", "On-call handbook.md")
    # One page that is gone would make the listing look complete when it is not.
    del world.sim.company["pages"]["page-oncall"]
    found = library(profile="operations")
    assert (
        "handbook: your account cannot see it, or one of its pages is gone" in found.gaps
        and found.search("ordering", ["handbook"]) == []
    )


def test_a_host_that_is_down_is_a_gap(world, library):
    world.sim.failures.append({"path": "/gitlab", "status": 502, "times": 1000})
    found = library()
    assert len(found.gaps) == 3 and set(found.contributors) == {"orders", "storefront", "search"}
    assert found.search("order")


def test_files_that_cannot_be_read_are_counted_and_tried_again(world, library):
    world.commit("orders", {f"docs/{n}.md": f"zebra {n}\n".encode() for n in range(40)})
    world.sim.failures.append({"path": "/git/blobs/", "status": 502, "times": 100_000})
    found = library()
    orders = [gap for gap in found.gaps if gap.startswith("orders: ")]
    assert len(orders) == 1 and "files could not be read" in orders[0]
    assert found.search("zebra") == []
    world.sim.failures.clear()
    found = library()
    assert found.gaps == [] and found.search("zebra")


def test_work_stops_when_it_is_no_longer_wanted(library):
    class Gone(Exception):
        pass

    def alive():
        raise Gone

    with pytest.raises(Gone):
        library(alive=alive)


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"a\r\nb", "a\nb"),
        ("ő".encode(), "ő"),
        ("\ufeffő".encode(), "ő"),
        ("ő".encode("utf-16"), "ő"),
        (b"J\xfcrgen", "Jürgen"),
        (b"", ""),
        (b"a\0b", None),
    ],
)
def test_text_is_read_in_the_encodings_people_use(data, text):
    assert decoded(data) == text


def test_exact_text_in_a_question():
    assert exact('Where is "refund window" in order.placed or /api/orders/{id}?') == [
        "refund window",
        "order.placed",
        "api/orders/{id}",
    ]
    assert exact("What does it do?") == [] == exact('"" "a"')


def test_an_earlier_revision_is_opened_as_it_was(world, library):
    repository = world.repository("orders")
    before = repository.branches["main"]
    world.commit("orders", {"docs/ordering.md": b"# Ordering\nNew.\n"})
    found = library()
    old = found.past("orders", "docs/ordering.md", before)
    assert old.revision == before and old.text != "# Ordering\nNew."
    assert found.open("orders", "docs/ordering.md").text == "# Ordering\nNew."
    with pytest.raises(NotFound):
        found.past("orders", "docs/never.md", before)
    for revision in ("no-such-branch", "0" * 40):
        with pytest.raises(NotFound):
            found.past("orders", "docs/ordering.md", revision)
    for revision in ("../main", "main?x=1", "-n"):
        with pytest.raises(Invalid):
            found.past("orders", "docs/ordering.md", revision)


def test_an_earlier_revision_does_not_show_what_is_hidden_now(world, library):
    before = world.commit("orders", {".env": b"KEY=zebra\n", "a.txt": b"one\n"})
    found = library()
    with pytest.raises(NotFound):
        found.past("orders", ".env", before)
    with pytest.raises(NotFound):
        found.past("nowhere", "a.txt", before)
    found = library("bob", without=("ledger",))
    with pytest.raises(Denied, match="link an account"):
        found.past("ledger", "ledger/accounts.py", "main")
    with pytest.raises(NotFound):
        found.past("storefront", "src/api.ts", "main")


def test_only_the_named_sources_are_listed(world, database):
    session = world.gate.session(world.link("alice").owner, world.context)
    found = Library(session, world.context, "backend", Files(database), names=["orders"])
    assert set(found.contributors) == {"orders"}
    assert not any("/shipping" in request.path for request in world.sim.requests)
    with pytest.raises(NotFound):
        found.past("shipping", "README.md", "main")

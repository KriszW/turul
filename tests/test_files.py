"""Stored files are found by content and only among the ids a caller may use."""

from datetime import timedelta

import psycopg
import pytest

from tests.conftest import needs_databases
from turul.knowledge.passages import split, terms, vector
from turul.storage import Files

pytestmark = needs_databases

TEXTS = {
    "src/orders.py": "class OrderPlaced:\n    order_id: str\n\ndef cancel(order):\n    refund()\n",
    "docs/refunds.md": "# Refunds\nA refund is paid within 5 days.\n# Other\nNothing here.\n",
    "src/labels.ts": "export const label = 'order.placed';\n// 100% of order_x\n",
}


@pytest.fixture
def files(database):
    return Files(database)


def store(files, binding="b1", texts=TEXTS):
    return {
        path: files.add(
            binding,
            path,
            f"d-{path}",
            text,
            [(p.first, p.last, p.title, vector(path, p.title, p.text)) for p in split(path, text)],
        )
        for path, text in texts.items()
    }


def paths(ids, found):
    names = {number: path for path, number in ids.items()}
    return [names[item.file if hasattr(item, "file") else item] for item in found]


def test_a_file_is_stored_once_per_content(files):
    ids = store(files)
    assert store(files) == ids
    entries = [(path, f"d-{path}") for path in TEXTS]
    assert files.known("b1", [*entries, ("src/new.py", "d")]) == {
        (path, f"d-{path}"): number for path, number in ids.items()
    }
    assert files.known("b1", []) == {}
    assert files.known("b1", [("src/orders.py", "another digest")]) == {}
    assert files.bodies(ids.values()) == {ids[path]: text for path, text in TEXTS.items()}


def test_repositories_do_not_share_files(files):
    first, second = store(files), store(files, "b2")
    assert not set(first.values()) & set(second.values())
    assert files.known("b3", [("src/orders.py", "d-src/orders.py")]) == {}


def test_search_ranks_what_is_about_the_question(files):
    ids = store(files)
    found = files.search([*ids.values()], terms("When are refunds paid?"))
    assert paths(ids, found)[0] == "docs/refunds.md"
    assert (found[0].first, found[0].last, found[0].title) == (1, 2, "Refunds")
    assert paths(ids, files.search([*ids.values()], terms("OrderPlaced")))[0] == "src/orders.py"
    assert files.search([*ids.values()], terms("kubernetes")) == []
    assert files.search([*ids.values()], []) == []


def test_only_the_given_files_are_searched(files):
    ids = store(files)
    allowed = [ids["src/labels.ts"]]
    assert paths(ids, files.search(allowed, terms("order refund"))) == ["src/labels.ts"]
    assert files.search([], terms("order")) == []
    assert files.containing(allowed, "OrderPlaced") == []
    assert files.containing([], "order") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("order.placed", ["src/labels.ts"]),
        ("ORDER.PLACED", ["src/labels.ts"]),
        ("100%", ["src/labels.ts"]),
        ("order_x", ["src/labels.ts"]),
        ("order%placed", []),
        ("orderXid", []),
        ("\\", []),
    ],
)
def test_exact_text_is_taken_literally(files, text, expected):
    ids = store(files)
    assert paths(ids, files.containing([*ids.values()], text)) == expected


def test_content_that_is_not_text_is_remembered_but_never_found(files):
    number = files.add("b1", "logo.png", "d", None)
    assert files.known("b1", [("logo.png", "d")]) == {("logo.png", "d"): number}
    assert files.bodies([number]) == {} and files.containing([number], "a") == []


def test_parsed_files_belong_to_one_parser_and_its_settings(files):
    ids = store(files)
    one, two, _ = ids.values()
    files.add_graphs("s1", [(one, b"1"), (two, b"2"), (999_999, b"3")])
    assert files.graphs(ids.values(), "s1") == {one: b"1", two: b"2"}
    files.add_graphs("s2", [(one, b"4")])
    assert files.graphs(ids.values(), "s1") == {two: b"2"}
    assert files.graphs(ids.values(), "s2") == {one: b"4"}


def test_unused_files_are_removed_with_everything_about_them(files, postgres):
    ids = store(files)
    files.add_graphs("s1", [(number, b"1") for number in ids.values()])
    with psycopg.connect(postgres) as connection:
        connection.execute("update files set used_on = used_on - 40")
    # Seeing a file in a listing again keeps it.
    files.known("b1", [("src/orders.py", "d-src/orders.py")])
    assert files.purge(timedelta(days=30)) == 2
    assert [*files.bodies(ids.values())] == [ids["src/orders.py"]]
    with psycopg.connect(postgres) as connection:
        for table in ("passages", "graphs"):
            rows = connection.execute(f"select distinct file_id from {table}").fetchall()
            assert rows == [(ids["src/orders.py"],)]

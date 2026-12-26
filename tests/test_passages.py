"""How files are cut and which words can find them."""

import pytest

from turul.knowledge.passages import (
    CHARACTERS,
    LINES,
    keywords,
    split,
    spoken,
    terms,
    vector,
    words,
)


def test_names_are_found_whole_and_by_their_parts():
    assert [*words("OrderPlaced order_id HTTPServer2 _private Számla")] == [
        *("orderplaced", "order", "placed", "order_id", "order", "id"),
        *("httpserver2", "http", "server", "2", "private", "szamla"),
    ]
    assert [*words("... --- ''")] == []
    assert [*words("x" * 500)] == []


def test_a_question_becomes_the_words_that_matter():
    assert terms("What does the refunds service do?") == ["'refund':*", "'servic':*"]
    assert terms("Why are cancellations failing?") == ["'cancel':*", "'fail':*"]
    assert terms("OrderPlaced") == ["'orderplac':*", "'order':*", "'plac':*"]
    assert terms("is it the") == [] == terms("")
    assert terms("id 42") == ["'id'", "'42'"]
    # A key is one word, although it is written with two.
    assert terms("Why is SHOP-12 open?") == ["'shop' <-> '12'", "'open':*"]
    assert terms("SHOP-12 of the shop") == ["'shop' <-> '12'", "'shop':*"]
    assert len(terms(" ".join(f"word{n}x" for n in range(99)))) == 16


@pytest.mark.parametrize("text", ["it's", "a':* | 'b", "\\' & !", "x\0y", "<->"])
def test_no_input_can_become_search_syntax(text):
    for part in (*terms(text), *vector("a", "b", text).split()):
        assert part.count("'") == 2 and "\\" not in part and "\0" not in part


def test_a_document_is_cut_at_its_headings():
    text = "intro\n# Orders\none\n## Refunds\ntwo\n```\n# not a heading\n```\n## Limits\nthree\n"
    assert [(p.first, p.last, p.title) for p in split("docs/a.md", text)] == [
        (1, 1, ""),
        (2, 3, "Orders"),
        (4, 8, "Orders > Refunds"),
        (9, 10, "Orders > Limits"),
    ]


def test_code_is_cut_between_top_level_parts():
    block = "def work():\n" + "    step()\n" * 28 + "\n"
    found = split("a.py", block * 4)
    assert [(p.first, p.last) for p in found] == [(1, 60), (61, 120)]
    assert all(p.text.startswith("def work") for p in found)


@pytest.mark.parametrize(
    "text",
    ["x\n" * 1000, "y" * 50_000, ("z" * 1000 + "\n") * 40, "\n" * 500, "", "a\r\nb", "one"],
)
def test_every_line_is_in_exactly_one_passage(text):
    found = split("a.txt", text)
    lines = text.split("\n")
    covered = [number for p in found for number in range(p.first, p.last + 1)]
    assert covered == sorted(set(covered))
    missing = set(range(1, len(lines) + 1)) - set(covered)
    assert not [number for number in missing if lines[number - 1].strip()]
    for p in found:
        assert p.text == "\n".join(lines[p.first - 1 : p.last])
        assert p.last - p.first < LINES
        assert len(p.text) <= CHARACTERS or p.first == p.last


@pytest.mark.parametrize(
    ("asked", "written"),
    [("cancelled", "cancel"), ("orders", "order"), ("shipping", "ship"), ("running", "run")],
)
def test_other_forms_of_a_word_are_found(asked, written):
    (word,) = keywords(asked)
    assert written.startswith(word) and asked.startswith(word)


def test_short_words_keep_their_last_letters():
    assert keywords("billing passes") == ["bill", "pass"]


def test_the_whole_words_behind_a_keyword_are_kept_as_they_were_written():
    asked = "Why was a Törlés cancelled, or its cancellation of OrderPlaced?"
    assert spoken(asked) == {
        "torl": ("törlés",),
        "cancel": ("cancelled", "cancellation"),
        "orderplac": ("orderplaced",),
        "order": ("order",),
        "plac": ("placed",),
    }
    assert {*spoken(asked)} == {*keywords(asked)}
    # An accent can also be written as a character of its own.
    assert spoken("to\u0308rle\u0301s") == {"torl": ("törlés",)}
    assert spoken("is it the") == {} == spoken("")

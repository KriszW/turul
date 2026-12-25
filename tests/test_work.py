"""Tickets and documents as people search and open them: Jira, Azure Boards and Notion."""

from datetime import UTC, datetime, timedelta

import pytest

from lab.simulator.systems import CANARIES
from tests.test_context_providers import CASES
from turul.errors import Denied, Invalid, NotFound, Unavailable
from turul.knowledge.passages import keywords, spoken
from turul.providers.sdk import Search

PAGES = CASES["notion"] | {"pages": ["page-ordering", "page-oncall"]}


@pytest.fixture
def jira(connect):
    return connect("jira", CASES["jira"])


@pytest.fixture
def boards(connect):
    return connect("azure-boards", CASES["azure-boards"])


def keys(facts):
    return [fact.reference for fact in facts]


def test_a_ticket_with_all_words_comes_before_one_with_some(jira):
    assert keys(jira.search(Search(("cancel",)))) == ["SHOP-12"]
    assert keys(jira.search(Search(("refund", "customer")))) == ["SHOP-15", "SHOP-12"]
    assert keys(jira.search(Search(("refund", "customer"), most=1))) == ["SHOP-15"]
    assert jira.search(Search(("submarine",))) == []


def test_a_second_search_is_only_sent_when_there_is_room(jira, sim):
    jira.search(Search(("refund", "deadline"), most=1))
    assert len([r for r in sim.requests if r.path.endswith("/search/jql")]) == 1


def test_tickets_are_limited_by_when_they_changed(jira, sim):
    everything = jira.search(Search(()))
    assert keys(everything) == ["SHOP-12", "SHOP-19", "SHOP-15", "SHOP-7"]
    after = sim.at(20)
    assert keys(jira.search(Search((), since=after))) == ["SHOP-12", "SHOP-19"]
    assert keys(jira.search(Search((), until=after))) == ["SHOP-15", "SHOP-7"]
    # Jira only compares days, so the exact time is checked here.
    changed = everything[0].at
    assert keys(jira.search(Search((), since=changed, until=changed))) == ["SHOP-12"]
    assert jira.search(Search((), since=changed + timedelta(seconds=1))) == []


@pytest.mark.parametrize("word", ['a" OR project = "HR', "a'", "two words", "", "a*", "a-b"])
def test_text_cannot_become_part_of_a_query(word):
    with pytest.raises(Invalid):
        Search((word,))
    with pytest.raises(Invalid):
        Search(("fine",), said={"fine": (word,)})


@pytest.mark.parametrize(
    ("kind", "part", "key"), [("jira", "tickets", "SHOP-19"), ("azure-boards", "items", 81)]
)
def test_words_with_accents_are_found_whichever_way_they_are_written(connect, sim, kind, part, key):
    sim.company[part][key]["text"] = "A törlést csak munkatárs végezheti."
    provider = connect(kind, CASES[kind])
    asked = "Ki végezheti a törlés műveletét?"
    words = tuple(keywords(asked))
    assert keys(provider.search(Search(words, said=spoken(asked)))) == [str(key)]
    # Without the words as they were written, this system does not find them.
    assert provider.search(Search(words)) == []
    # The text with more of the words comes first, although it is the oldest one.
    sim.company[part][key]["ago"] = 500
    asked += " The order, the search, the customer?"
    query = Search(tuple(keywords(asked)), said=spoken(asked))
    found = keys(provider.search(query))
    assert found[0] == str(key) and len(found) > 1


def test_a_ticket_is_opened_with_its_links_and_remarks(jira):
    found = jira.item("SHOP-12")
    text = found.text
    assert text.startswith("Only staff may cancel.")
    assert "Links:\nrelates to SHOP-15 Write down the refund deadline" in text
    # The oldest remark is first, although the newest are asked for.
    order = [text.index(part) for part in ("forwarded her", "The link has to go", "I still want")]
    assert order == sorted(order)
    assert "--- Dóra Kovács, 20" in text
    assert found.url.endswith("/browse/SHOP-12") and found.at
    roles = {(who.role, who.name) for who in found.people}
    assert {("reporter", "Dóra Kovács"), ("assignee", "Marcus Feld")} <= roles
    assert {("commenter", "Priya Raman"), ("mentioned", "Dóra Kovács")} <= roles
    assert "marcus.feld@shop.example" in found.people[1].aliases
    # The other side of a link says it in its own words.
    assert "is blocked by SHOP-7" in jira.item("SHOP-15").text


@pytest.mark.parametrize("key", ["HR-1", "SHOP-404", "SHOP", "SHOP-12/../HR-1", "commit 1", ""])
def test_a_ticket_out_of_reach_cannot_be_opened(jira, key):
    with pytest.raises(NotFound):
        jira.item(key)


def test_a_ticket_says_when_older_remarks_are_missing(connect, sim, monkeypatch):
    monkeypatch.setattr("turul.providers.work.REMARKS", 1)
    text = connect("jira", CASES["jira"]).item("SHOP-12").text
    assert "[older remarks are not shown]" in text
    assert "I still want" in text and "forwarded her" not in text


@pytest.mark.parametrize(("kind", "key"), [("jira", "SHOP-12"), ("azure-boards", "77")])
def test_remarks_that_cannot_be_read_are_not_left_out_quietly(connect, sim, kind, key):
    sim.failures.append({"path": "/comments?$", "status": 500})
    with pytest.raises(Unavailable):
        connect(kind, CASES[kind]).item(key)


@pytest.mark.parametrize(("kind", "key"), [("jira", "SHOP-12"), ("azure-boards", "77")])
def test_tickets_are_searched_with_the_access_of_the_person(connect, sim, kind, key):
    stranger = connect(kind, CASES[kind], user="eve")
    for attempt in (lambda: stranger.search(Search(("cancel",))), lambda: stranger.item(key)):
        with pytest.raises(Denied):
            attempt()
    sim.failures.append({"path": "search|wiql", "status": 503, "body": CANARIES["secret"]})
    with pytest.raises(Unavailable) as error:
        connect(kind, CASES[kind]).search(Search(("cancel",)))
    assert CANARIES["secret"] not in str(error.value)


def test_a_hidden_gateway_address_is_not_offered_as_a_link(connect, sim):
    provider = connect("jira", CASES["jira"])
    options = provider.options.model_copy(update={"endpoint": "https://api.atlassian.com/ex/1"})
    issue = provider._issue("SHOP-12")
    provider.options = options
    assert provider._fact(issue).url is None


def test_work_items_are_searched_in_their_project_only(boards, sim):
    assert keys(boards.search(Search(("buyer",)))) == ["77"]
    # Item 90 fits too, but belongs to a project that is not configured.
    assert keys(boards.search(Search(("search", "index", "salaries")))) == ["81"]
    assert keys(boards.search(Search(()))) == ["77", "81"]
    assert keys(boards.search(Search((), until=sim.at(20)))) == ["81"]
    assert keys(boards.search(Search((), since=sim.at(20)))) == ["77"]
    assert boards.search(Search(("submarine",))) == []


def test_a_work_item_removed_during_a_search_is_left_out(boards, sim):
    sim.live["removed_item"] = 81
    assert keys(boards.search(Search(()))) == ["77"]


def test_a_work_item_is_opened_with_its_links_and_remarks(boards):
    found = boards.item("77")
    assert found.text.startswith("Use buyer everywhere.\nAll services.")
    assert "Links:\nRelated 81\nPull Request 101" in found.text
    assert "both names until the end of the quarter" in found.text and "<" not in found.text
    assert {who.name for who in found.people} == {"Priya Raman", "Marcus Feld"}
    assert found.url.endswith("/shop/_workitems/edit/77")
    # The number exists, but in another project of the same organization.
    for missing in ("90", "404", "SHOP-12", "77/comments", ""):
        with pytest.raises(NotFound):
            boards.item(missing)


def test_pages_are_listed_completely_and_read_as_markdown(connect):
    notion = connect("notion", PAGES)
    ordering, oncall = notion.files(notion.current())
    assert (ordering.path, oncall.path) == ("Ordering handbook.md", "On-call handbook.md")
    assert ordering.digest.startswith("page-ordering@")
    # The same content has the same digest, so it is not read again.
    assert notion.files(notion.current()) == [ordering, oncall]
    assert notion.read("", oncall).decode().splitlines()[:2] == [
        "# Orders time out",
        "- Look for a session that holds a lock on order_totals. Writers wait behind it.",
    ]


def test_an_edited_page_is_another_version_even_within_a_minute(connect, sim):
    now = datetime.now(UTC)
    notion = connect("notion", CASES["notion"], now=lambda: now)
    (before,) = notion.files("")
    sim.company["pages"]["page-ordering"]["ago"] = 0
    sim.clock = lambda: now.timestamp()
    edited = now.replace(minute=0, second=0, microsecond=0)
    first = connect("notion", CASES["notion"], now=lambda: edited + timedelta(seconds=5))
    second = connect("notion", CASES["notion"], now=lambda: edited + timedelta(seconds=9))
    digests = {before.digest, first.files("")[0].digest, second.files("")[0].digest}
    assert len(digests) == 3


def test_pages_with_the_same_title_keep_apart(connect, sim):
    sim.company["pages"]["page-oncall"]["title"] = "Ordering/handbook"
    sim.company["pages"]["page-ordering"]["title"] = "Ordering handbook"
    names = [entry.path for entry in connect("notion", PAGES).files("")]
    assert names == ["Ordering handbook.md", "Ordering handbook page-oncall.md"]


def test_a_page_that_is_gone_makes_the_listing_incomplete(connect):
    with pytest.raises(NotFound):
        connect("notion", PAGES | {"pages": ["page-ordering", "page-gone"]}).files("")
    with pytest.raises(Denied):
        connect("notion", PAGES, user="eve").files("")


def test_documents_are_never_cut_quietly(connect, sim):
    sim.company["pages"]["page-ordering"]["blocks"] = [{"text": f"Line {n}"} for n in range(25)]
    with pytest.raises(Unavailable) as error:
        connect("notion", CASES["notion"]).facts(None)
    assert "too long" in str(error.value)

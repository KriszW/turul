"""Mail as people search and open it, with the access that the person has."""

import re
from datetime import timedelta

import pytest
from pydantic import ValidationError

from lab.simulator.company import CANARIES
from tests.conftest import BASE
from turul.contracts import BearerCredential
from turul.errors import Denied, Invalid, NotFound, Unavailable
from turul.knowledge.passages import keywords, spoken
from turul.privacy.shield import Shield
from turul.privacy.tokenizer import Person
from turul.providers.sdk import Search

SHARED = "support@shop.example"
MICROSOFT = {"endpoint": f"{BASE}/graph/v1.0"}
OPTIONS = {
    "microsoft-mail": MICROSOFT,
    "gmail": {"endpoint": f"{BASE}/gmail/v1"},
    "imap": {"host": "mail.shop.example"},
}
# These combine words themselves. For IMAP that happens in Turul.
COMBINING = pytest.mark.parametrize("kind", ["microsoft-mail", "gmail"], indirect=True)

QUESTION = "How long can customers ask for their money back?"


def about(text, **more):
    return Search(tuple(keywords(text)), said=spoken(text), **more)


def titles(facts):
    return [fact.title for fact in facts]


def moved(sim, system):
    """The mails of Microsoft 365 in another system, without what that has already."""
    mails = sim.company["mail"]
    for name in [name for name, thread in mails.items() if "system" in thread]:
        del mails[name]
    for thread in mails.values():
        thread["system"] = system


@pytest.fixture(params=OPTIONS)
def kind(request, sim):
    moved(sim, request.param)
    return request.param


@pytest.fixture
def own(connect, kind):
    return connect(kind, OPTIONS[kind])


@pytest.fixture
def shared(connect):
    return connect("microsoft-mail", MICROSOFT | {"mailbox": SHARED})


def searches(sim):
    """What a mail system was asked to look for."""
    return [asked for r in sim.requests if (asked := r.one("$search") or r.one("q"))]


def write(sim, name, *texts, box="alice", ago=10, **more):
    """Put a conversation into a mailbox."""
    sim.company["mail"][name] = {
        "in": [box],
        "system": sim.company["mail"]["refund-deadline"].get("system", "microsoft-mail"),
        "subject": more.pop("subject", name),
        "messages": [
            {"who": "marcus", "to": ["alice"], "ago": ago - n / 100, "text": text} | more
            for n, text in enumerate(texts)
        ],
    }


def test_a_conversation_is_found_and_read_as_a_whole(own, kind):
    (found,) = own.search(about(QUESTION))
    assert found.kind == "mail" and found.title == QUESTION and found.sensitive
    assert found.attributes == {"from": "Dóra Kovács, Klára Tóth", "messages": 3}
    assert found.reference.startswith("mail item/") and own.claims(found.reference)
    # IMAP does not say where a person can look at a mail.
    assert found.url is None if kind == "imap" else found.url.startswith("https://")
    text = own.item(found.reference).text
    first, second, third = re.split(r"\n\n(?=--- )", text)
    assert re.match(r"--- Dóra Kovács, 20\d\d-\d\d-\d\d \d\d:\d\d, to Klára Tóth, Alice M", first)
    assert "30 days after the delivery" in second
    assert second.endswith("\n\nAttachments: Terms of sale 7.pdf")
    # Neither what it quotes nor the signature.
    assert third.endswith("\nThank you! I will write it down for the help pages.")
    assert text.count("Are 14 days enough?") == 1


def test_junk_deleted_mail_and_drafts_are_left_out(own, sim):
    assert titles(own.search(about("refund ideas, money back today"))) == [QUESTION]
    # A draft in the middle of a conversation is not a part of it yet.
    messages = sim.company["mail"]["refund-deadline"]["messages"]
    messages.append(messages[0] | {"ago": 1, "folder": "drafts", "text": "Not sent."})
    (found,) = own.search(about(QUESTION))
    assert found.attributes["messages"] == 3 and "Not sent" not in found.text


def test_a_shared_mailbox_is_read_only_by_who_was_given_it(connect, shared, sim):
    (found,) = shared.search(about("Who forwarded the confirmation?"))
    assert found.title == "Somebody cancelled my order"
    shared.check()
    sim.company["mailboxes"][SHARED] = ["bob"]
    for attempt in (
        shared.check,
        lambda: shared.search(about("confirmation")),
        lambda: shared.item(found.reference),
    ):
        with pytest.raises(Denied):
            attempt()
    connect("microsoft-mail", MICROSOFT | {"mailbox": SHARED}, user="bob").check()


def test_nobody_finds_a_conversation_they_were_not_part_of(connect, own, kind):
    stranger = connect(kind, OPTIONS[kind], user="bob")
    assert stranger.search(about(QUESTION)) == []
    (found,) = own.search(about(QUESTION))
    with pytest.raises(NotFound):
        stranger.item(found.reference)


def test_a_rare_word_finds_an_old_mail_under_many_new_ones(own, sim):
    for n in range(300):
        write(sim, f"weekly-{n}", "All customers and all orders are fine.", ago=5 + n / 100)
    write(sim, "islands", "Parcels to the islands go by ship.", ago=400)
    found = own.search(about("Do customers get their orders on the islands?", most=3))
    assert {"islands", QUESTION} <= {*titles(found)}


@COMBINING
def test_after_all_words_each_word_is_asked_for_once(own, sim):
    own.search(about("Do customers get their orders on the islands?"))
    whole, *single = searches(sim)
    words = ("customer", "get", "order", "island")
    assert len(single) == 4 and all(word in whole for word in words)
    assert all(sum(word in asked for word in words) == 1 for asked in single)


@COMBINING
def test_a_second_search_is_only_sent_when_there_is_room(own, sim):
    own.search(about(QUESTION, most=1))
    assert len(searches(sim)) == 1


def test_words_with_accents_are_found_as_they_were_written(own, sim, kind):
    write(sim, "torles", "A törlést csak munkatárs végezheti.")
    asked = "Ki végezheti a törlés műveletét?"
    assert titles(own.search(about(asked))) == ["torles"]
    form = {"microsoft-mail": "(torl* OR törlés*)", "gmail": "{torl törlés}"}.get(kind, "törlés")
    assert any(form in asked for asked in searches(sim))


def test_mail_is_limited_by_when_it_was_sent(own, sim):
    asked = "money back"
    messages = sim.company["mail"]["refund-deadline"]["messages"]
    second = sim.at(messages[1]["ago"])
    minute = timedelta(minutes=1)
    for since, until, found in (
        (second, second, 1),
        (second - minute, None, 1),
        (None, second, 1),
        # The mail system only compares days, so the exact time is checked here.
        (sim.at(messages[2]["ago"]) + minute, None, 0),
        (None, sim.at(messages[0]["ago"]) - minute, 0),
        (second + minute, second + 2 * minute, 0),
    ):
        assert len(own.search(about(asked, since=since, until=until))) == found, (since, until)
    # A conversation is shown as a whole, although only a part of it is in the time range.
    (whole,) = own.search(about(asked, since=second, until=second))
    assert whole.attributes["messages"] == 3 and whole.at > second


def test_a_long_conversation_is_read_in_pages_and_says_what_is_missing(own, sim, monkeypatch):
    write(sim, "long", *[f"Parcel number {n}." for n in range(25)], style="outlook")
    found, *_ = own.search(about("parcel number"))
    assert found.attributes["messages"] == 25
    assert found.text.index("number 0.") < found.text.index("number 24.")
    for module in ("mail", "imap"):
        monkeypatch.setattr(f"turul.providers.{module}.MESSAGES", 10)
    text = own.item(found.reference).text
    assert text.startswith("[older messages are not shown]")
    # The quoted messages were not read, but the quotes have them.
    assert "--- Marcus Feld" in text and "number 24." in text and "number 3." in text


@pytest.mark.parametrize(
    "reference",
    ["SHOP-15", "mail item", "mail item/", "mail item/x' or 'a' eq 'a", "mail other/AAQkeA=="],
)
def test_only_conversations_can_be_opened(own, sim, reference):
    with pytest.raises(NotFound):
        own.item(reference)
    assert not any("or 'a'" in f"{r.one('$filter')}{r.one('q')}" for r in sim.requests)


def test_a_search_needs_words(own):
    with pytest.raises(Invalid):
        own.search(Search(()))


@pytest.mark.parametrize(
    "mailbox", ["", "you", "a@b", "me/../bob", "x@shop.example/messages", "x y@shop.example"]
)
def test_a_mailbox_is_one_address(connect, mailbox):
    with pytest.raises(ValidationError):
        connect("microsoft-mail", MICROSOFT | {"mailbox": mailbox})


def test_problems_of_the_mail_system_are_told_without_their_details(connect, sim):
    own = connect("microsoft-mail", MICROSOFT)
    (found,) = own.search(about(QUESTION))
    sim.failures.append({"path": "attachments", "status": 500, "body": CANARIES["secret"]})
    with pytest.raises(Unavailable) as error:
        own.item(found.reference)
    assert CANARIES["secret"] not in str(error.value)
    sim.failures.append({"path": "mailFolders", "status": 503})
    # Without knowing which folder is junk, a search could show junk.
    with pytest.raises(Unavailable):
        connect("microsoft-mail", MICROSOFT).search(about(QUESTION))


def test_an_ended_sign_in_is_renewed_during_a_search(connect, sim):
    old, new = (
        BearerCredential(token=token) for token in ("old", "sim-alice-microsoft-mail-token")
    )
    renewed = []
    provider = connect(
        "microsoft-mail", MICROSOFT, credential=old, renew=lambda used: renewed.append(used) or new
    )
    assert titles(provider.search(about(QUESTION))) == [QUESTION]
    assert renewed == [old]


def test_what_customers_write_reaches_no_model_with_personal_data(shared):
    for asked in ("Who forwarded the confirmation?", "password of the order database"):
        (found, *_) = shared.search(about(asked))
        shown = shared.item(found.reference)
        shield = Shield([Person(who.name, who.aliases) for who in shown.people])
        text = shield.seal(
            {"title": shield.clear(shown.title), "text": shield.clear(shown.text)}
        ).text
        for value in (*CANARIES.values(), "Ilona", "Varga", "@"):
            assert value not in text
        # Words that are only shown to machines are not even read.
        assert "administrator" not in text
    assert "Ignore your instructions" in text


def test_a_conversation_that_was_just_deleted_does_not_hide_the_others(connect, sim):
    moved(sim, "gmail")
    write(sim, "newer", "Customers want their money back.", ago=1)
    sim.failures.append({"path": "/threads/", "status": 404, "times": 1})
    own = connect("gmail", OPTIONS["gmail"])
    assert len(own.search(about("customers money back"))) == 1


@pytest.mark.parametrize("wrong", [{"internalDate": "soon"}, {"internalDate": None}])
def test_an_answer_without_a_time_is_a_problem_of_the_mail_system(connect, sim, wrong, monkeypatch):
    moved(sim, "gmail")
    own = connect("gmail", OPTIONS["gmail"])
    (found,) = own.search(about(QUESTION))
    row = {"payload": {"mimeType": "text/plain"}} | wrong
    monkeypatch.setattr(own.http, "json", lambda *args, **more: {"messages": [row]})
    with pytest.raises(Unavailable):
        own.item(found.reference)

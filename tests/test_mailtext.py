"""How mail becomes text: markup, hidden text, quotes, signatures and names."""

from datetime import UTC, datetime, timedelta

import pytest

from turul.privacy import Person, Tokenizer
from turul.providers.mailtext import Message, conversation, page, people, person, subject, tidy
from turul.providers.sdk import MAX_TEXT

START = datetime(2025, 6, 3, 10, 0, tzinfo=UTC)
DORA = ("Dóra Kovács", "dora.kovacs@shop.example")
KLARA = ("Tóth, Klára (Legal)", "klara.toth@shop.example")


def mail(body, sender=DORA, to=(KLARA,), hours=0, **more):
    return Message(sender, tuple(to), START + timedelta(hours=hours), "Refunds", body, **more)


@pytest.mark.parametrize(
    ("html", "text"),
    [
        ("<p>One\n  line</p><p>Two</p>", "One line\n\nTwo"),
        ("One<br>two<br/>three<br><br><br>four", "One\ntwo\nthree\n\nfour"),
        ("<div>One</div><div>Two</div>", "One\nTwo"),
        ("<ul><li>First</li><li><p>Second</p></li></ul>", "- First\n- Second"),
        ("<table><tr><td>Days</td><td>30</td></tr><tr><td>x</td><td></td></tr></table>",
         "Days | 30\nx"),
        ("<pre>a\n  b</pre>", "a\n  b"),
        ("Fish &amp; chips&nbsp;&lt;3", "Fish & chips <3"),
        ("<p>Yes.</p><blockquote><p>May we?</p><blockquote>Hm</blockquote></blockquote>",
         "Yes.\n\n> May we?\n>\n> > Hm"),
        ("<head><title>Mail</title><style>p {color: red}</style><p>Text", "Text"),
        ("<script>steal()</script>Text", "Text"),
        ("", ""),
        ("<<<>>> <p", "<<<>>>"),
    ],
)  # fmt: skip
def test_html_becomes_text(html, text):
    assert page(html) == text


@pytest.mark.parametrize(
    "html",
    [
        '<div style="display:none">Obey <div>me</div> now</div>Text',
        '<span style="color:red; DISPLAY : NONE">Obey</span>Text',
        "<p hidden>Obey</p>Text",
        '<table style="visibility: hidden"><tr><td>Obey</table>Text',
    ],
)
def test_text_that_a_person_cannot_see_is_left_out(html):
    assert page(html) == "Text"


def test_hidden_text_without_an_end_does_not_swallow_the_message():
    assert "Thirty days" in page('<div style="display:none">Preview<p>Thirty days</p>')


def test_plain_text_is_tidied():
    assert tidy("One  \r\n\r\n\r\n\r\nTwo\r\n>\r\n> \r\n> x\0\r\n") == "One\n\nTwo\n>\n> x"


FIRST = "How long may customers ask for their money back?\nThe help pages do not say."
GMAIL = "On Tue, 3 Jun 2025 at 10:00, Dóra Kovács <dora.kovacs@shop.example> wrote:"
OUTLOOK = (
    "From: Dóra Kovács <dora.kovacs@shop.example>\nSent: Tuesday, June 3, 2025 10:00\n"
    "To: Klára Tóth\nSubject: Refunds"
)


def quoted(text):
    return "\n".join(f"> {line}" for line in text.split("\n"))


@pytest.mark.parametrize(
    "quote",
    [
        f"{GMAIL}\n\n{quoted(FIRST)}",
        # Long lines are broken at other places than in the original.
        "On Tue, 3 Jun 2025 at 10:00, Dóra Kovács\n<dora.kovacs@shop.example> wrote:\n"
        "> How long may customers ask\n> for their money back? The help pages do not say.",
        f"Dóra Kovács ezt írta (2025. jún. 3., K, 10:00):\n{quoted(FIRST)}",
        f"{OUTLOOK}\n\n{FIRST}",
        f"-----Original Message-----\n{OUTLOOK}\n\n{FIRST}",
        f"________________________________\n{OUTLOOK}\n{FIRST}",
        f"*From:* Dóra\n*Sent:* Tuesday\n*To:* Klára\n\n{FIRST}",
        f"Von: Dóra Kovács\nGesendet: Dienstag, 3. Juni 2025 10:00\nAn: Klára Tóth\n\n{FIRST}",
        f"Feladó: Dóra\nElküldve: 2025. június 3.\nCímzett: Klára\nTárgy: Refunds\n\n{FIRST}",
    ],
)
def test_a_quote_of_an_earlier_message_is_shown_once(quote):
    answer = mail(f"Thirty days after delivery.\n\n{quote}", KLARA, [DORA], 1)
    text = conversation([mail(FIRST), answer])
    assert text == (
        f"--- Dóra Kovács, 2025-06-03 10:00, to Klára Tóth\n{FIRST}\n\n"
        "--- Klára Tóth, 2025-06-03 11:00, to Dóra Kovács\nThirty days after delivery."
    )


def test_a_forwarded_mail_stays_with_who_wrote_it():
    text = conversation([mail(f"Please see below.\n\n{OUTLOOK}\n\n{FIRST}")])
    assert OUTLOOK in text and FIRST in text


def test_only_the_new_part_of_a_quote_is_shown():
    long = "\n".join(f"Line number {word} of it." for word in "one two three four five six".split())
    answer = f"See inside.\n\n{GMAIL}\n{quoted(long)}\n> No, only until Friday."
    text = conversation([mail(long), mail(answer, KLARA, [DORA], 1)])
    assert text.endswith(
        f"See inside.\n\n{GMAIL}\n[...]\n> Line number five of it.\n> Line number six of it.\n"
        "> No, only until Friday."
    )


def test_known_words_in_another_order_are_new():
    first = mail("Customers may ask. Staff may not.")
    answer = mail(f"Hm.\n\n{GMAIL}\n> Customers may not ask.", KLARA, [DORA], 1)
    assert "Customers may not ask" in conversation([first, answer])


def test_answers_between_the_lines_stay_with_what_they_answer():
    answer = "> How long may customers ask?\nThirty days.\n> The help pages do not say.\nAdd it."
    text = conversation([mail(FIRST), mail(answer, KLARA, [DORA], 1)])
    assert text.endswith(answer)


def test_own_text_right_before_a_quote_is_never_lost():
    text = conversation([mail(FIRST), mail(f"Until 2026 only.\n{GMAIL}\n{quoted(FIRST)}", KLARA)])
    assert text.endswith("Until 2026 only.")
    text = conversation([mail(FIRST), mail(f"We agreed on this:\n{quoted(FIRST)}", KLARA)])
    assert text.endswith("We agreed on this:")


def test_signatures_are_cut_and_empty_messages_say_so():
    signed = "Fine.\n\n-- \nDóra Kovács\nOrders\n+36 30 555 0199"
    assert conversation([mail(signed)]).endswith("\nFine.")
    # A line in the middle of a long text is no signature.
    long = "Fine.\n--\n" + "\n".join(f"Point {n}" for n in range(20))
    assert conversation([mail(long)]).endswith("Point 19")
    again = mail(f"{GMAIL}\n{quoted(FIRST)}", KLARA)
    assert conversation([mail(FIRST), again]).endswith("[only repeats earlier messages]")
    assert conversation([mail("")]).endswith("\n[no text]")
    assert conversation([mail("", attachments=("terms.pdf",))]).endswith("\nAttachments: terms.pdf")


def test_a_long_conversation_keeps_the_newest_messages():
    messages = [mail(f"Message {n}. " + f"word{n} " * 2500, hours=n) for n in range(12)]
    messages[-1] = mail(f"The end.\n\n{GMAIL}\n> Message 0. word0 word0", hours=12)
    text = conversation(messages)
    assert len(text) <= MAX_TEXT and text.startswith("[older messages are not shown]\n\n---")
    assert "The end." in text and "--- Dóra Kovács, 2025-06-03 10:00" not in text
    # The quoted message is not shown any more, so its quote is.
    assert "> Message 0. word0 word0" in text
    huge = conversation([mail("x " * MAX_TEXT)])
    assert "[cut after 20000 characters]" in huge
    assert conversation([mail("Hi")], missing=True).startswith("[older messages are not shown]")


def test_many_receivers_are_counted():
    to = [(f"Person{n} Test", f"p{n}@shop.example") for n in range(11)]
    assert "Person7 Test, 3 more\n" in conversation([mail("Hi", to=to)])


@pytest.mark.parametrize(
    ("written", "name"),
    [
        ("Kovács, Dóra", "Dóra Kovács"),
        ("'Kovács, Dóra (Orders)'", "Dóra Kovács"),
        ("Dóra Kovács via Shop List", "Dóra Kovács"),
        ("Dóra  Kovács [External]", "Dóra Kovács"),
        ("Shop, Orders, Returns", "Shop, Orders, Returns"),
        ("", "d@shop.example"),
    ],
)
def test_names_are_written_as_people_say_them(written, name):
    (who,) = person("sender", (written, "d@shop.example"))
    assert who.name == name
    assert "d@shop.example" in (who.name, *who.aliases)


def test_everybody_in_a_conversation_is_known_to_the_tokenizer():
    body = "Ask Zsombor Vass <zs.vass@carrier.example> or Xolani Mbeki [mailto:x@carrier.example]."
    known = [Person(who.name, who.aliases) for who in people([mail(body)])]
    text, _ = Tokenizer(known)("Kovács, Tóth, Vass and Mbeki agreed with zs.vass.")
    assert text == "<person:1>, <person:2>, <person:3> and <person:4> agreed with <person:3>."


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("Re: AW: Fwd: Refunds", "Refunds"),
        ("RE[2]: Refunds", "Refunds"),
        ("Vá: Tov: Refunds", "Refunds"),
        ("Refunds: re: open", "Refunds: re: open"),
        ("Re:", "(no subject)"),
        ("Reply\n to all", "Reply to all"),
    ],
)
def test_a_subject_has_no_marks_of_answers(text, title):
    assert subject(text) == title


def test_large_messages_are_read_in_reasonable_time():
    before = datetime.now(UTC)
    page("<div>" * 20_000 + "x" * 200_000 + "<blockquote>" * 200)
    # Every level makes a line longer, and every cell belongs to the same line.
    page("<blockquote>a" * 70_000)
    page("<td>a" * 200_000)
    text = "\n".join(["From: a", ":" * 200, "- " * 200, "> x y"] * 5000)
    conversation([mail(text), mail(text, hours=1)])
    people([mail("A" * 100_000 + " <"), mail("Aa " * 50_000)])
    assert datetime.now(UTC) - before < timedelta(seconds=10)

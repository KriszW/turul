"""People in logs, tickets, documents and code.

Names cannot be found with certainty, so the corpus below states what must be found and
what must stay. ``MISSED`` keeps the known limits visible: a case that starts to work
has to move, and a limit cannot grow unnoticed.
"""

import time
import unicodedata

import pytest

from turul.privacy import Person, Tokenizer

LOGS = [
    ("user=anna.kovacs login ok", ["anna.kovacs"]),
    ('{"customerName":"Kovács Anna","msg":"card declined for Anna Kovács"}', ["Kovács", "Anna"]),
    ('{"customer":"Kov\\u00e1cs Anna"}', ["Kov", "Anna"]),
    ('"{\\"firstName\\":\\"Ngozi\\",\\"orderId\\":\\"o-1\\"}"', ["Ngozi"]),
    ('FATAL: password authentication failed for user "jsmith"', ["jsmith"]),
    ("user anna.kovacs logged in", ["anna.kovacs"]),
    ("customerId=C-10442 retried, C-10442 failed", ["C-10442"]),
    ("GET /customers/C-10442/orders 200", ["C-10442"]),
    ("GET /orders?email=ann%40example.org&page=2", ["ann%40example.org"]),
    ("link /x/ann%40example.org sent", ["ann%40example.org"]),
    ("mail an\u200bna@example.org", ["na@example.org"]),
    ("at Place() in /home/anna/src/a.cs", ["anna"]),
    (r"at Place() in C:\Users\Anna\src\a.cs", ["Anna"]),
    ('{"dateOfBirth":"1980-02-03","shippingAddress":"1 High Street"}', ["1980-02-03", "1 High"]),
    ("device 00:1A:2B:3C:4D:5E joined", ["00:1A:2B:3C:4D:5E"]),
    ("displayName='Bao Nguyen' tenant=shop", ["Bao", "Nguyen"]),
    ("user jsmith logged in", ["jsmith"]),
    ('{"lastName":"Page"}', ["Page"]),
    ("Home address: 1 High Street, Leeds\nStatus: open", ["High Street", "Leeds"]),
    ("latitude=47.4979 longitude=19.0402", ["47", "4979", "0402"]),
]
PROSE = [
    ("Reported by Zoltán Tóth. Zoltán says it fails; Tóth agreed.", ["Zolt", "Tóth"]),
    ("Please call Mr. Okonkwo about order 1234.", ["Okonkwo"]),
    ("Ngozi Okonkwo cannot log in. Okonkwo tried twice.", ["Ngozi", "Okonkwo"]),
    ("The report came from Ngozi Okonkwo.", ["Ngozi", "Okonkwo"]),
    ("Hi Oluwaseun, the export works again.", ["Oluwaseun"]),
    ("Author: Szabó Péter\nStatus: Open", ["Szabó", "Péter"]),
    ("Talk to KOVACS ANNA or Mary O'Brien", ["KOVACS", "ANNA", "Mary", "O'Brien"]),
    ("I asked @bao.nguyen in the channel", ["bao.nguyen"]),
    ("Will Smith approved, Frank Miller did not.", ["Smith", "Miller"]),
    ("Jean-Pierre Dupont paid", ["Jean", "Dupont"]),
    ("Kovács Anna paid", ["Kov", "Anna"]),
    ("April Jones paid", ["April", "Jones"]),
    ("Asked by Jörg Strauß, and STRAUß again", ["rg", "Strau", "STRAU"]),
]
CODE = [
    ("// TODO(anna): remove", ["anna"]),
    ("/** @author Anna Kovács */", ["Anna", "Kovács"]),
    ("// Asked for by Anna Kovács in 2024", ["Anna", "Kovács"]),
    ('const password = "hunter22";', ["hunter22"]),
    ('var c = "Server=db;User Id=app;Password=hunter22;";', ["hunter22"]),
    ('mail("anna@example.org")', ["anna@example.org"]),
]
# What no layer finds. Known people from the providers are the answer to these.
MISSED = [
    ("Okonkwo has the same problem.", ["Okonkwo"]),
    ("anna has the same problem", ["anna"]),
    ("Grace has the same problem", ["Grace"]),
]


def found(text, style="text"):
    return Tokenizer()(text, style)[0]


@pytest.mark.parametrize(("text", "values"), LOGS + PROSE)
def test_people_in_text_become_tokens(text, values):
    result = found(text)
    assert not [value for value in values if value in result], result


@pytest.mark.parametrize(("text", "values"), CODE)
def test_people_and_secrets_in_code_become_tokens(text, values):
    result = found(text, "code")
    assert not [value for value in values if value in result], result


@pytest.mark.parametrize(("text", "values"), MISSED)
def test_known_limits_and_what_knowing_the_person_changes(text, values):
    assert all(value in found(text) for value in values)
    known = Tokenizer(Person(value) for value in values)
    assert not [value for value in values if value in known(text)[0]]


@pytest.mark.parametrize(
    "text",
    [
        "OrderService calls PaymentClient.Charge and publishes OrderPlaced to Service Bus",
        "Queue orders-dlq has 14 messages; pod orders-7d9f8b6c5-x2x9z restarted 3 times",
        "Mark the order as paid. Will the Grace period apply?",
        "Max Retries is 5 and Max Concurrent Calls is 10 for Azure Functions",
        "Deployed by Octopus Deploy to Production from Azure Pipelines",
        "customerId: string and userName: string",
        "Owner: platform-team\nContact: Payments Team",
        "user=root host=db1 user=postgres",
        "Use GET /customers/{id} or /users/v2",
        "traceId=4bf92f3577b34da6a3ce929d0e0e4736 region=westeurope status=500",
        "The Outbox Pattern moves events from Order Service to Shipping Service",
        "Workers use SKIP LOCKED; see @shop/events and Microsoft Entra",
        "Refunds need approval above 500 EUR since January 2024",
    ],
)
def test_what_an_answer_needs_stays_readable(text):
    assert found(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "public class Martin { string token = Read(); var user = GetUser(); }",
        "customerName: string; if (user.id === ownerId) { return user.email }",
        'var name = "Order"; customer: Customer; author = Author()',
        "login(password=password, token=token)",
        "record OrderPlaced(string OrderId, string CustomerId, long TotalCents);",
    ],
)
def test_code_without_personal_data_is_unchanged(text):
    assert found(text, "code") == text


def test_one_person_keeps_one_token_under_every_name():
    people = Tokenizer([Person("Ngozi Okonkwo", ("nokonkwo", "account-77f"))])
    text = "nokonkwo assigned; Okonkwo, Ngozi replied; NGOZI OKONKWO; Okonkwo left; account-77f"
    assert people(text)[0] == (
        "<person:1> assigned; <person:1> replied; <person:1>; <person:1> left; <person:1>"
    )
    assert people("ngozi.okonkwo and okonkwo")[0] == "<person:1> and <person:1>"
    assert people("Bao Nguyen said no")[0] == "<person:2> said no"


def test_a_full_name_later_in_the_text_explains_a_given_name_before_it():
    assert found("Anna called. Later Anna Kovács wrote.") == (
        "<person:1> called. Later <person:1> wrote."
    )


def test_a_value_learned_in_one_text_is_replaced_in_the_next():
    tokenizer = Tokenizer()
    assert tokenizer('{"userName":"jsmith"}')[0] == '{"userName":"<person:1>"}'
    assert tokenizer("job of jsmith failed")[0] == "job of <person:1> failed"


def test_names_of_systems_are_kept_even_when_an_account_has_the_same_name():
    kept = Tokenizer(keep=["fulfilment"])
    kept("user=fulfilment connected")
    assert kept("fulfilment restarted")[0] == "fulfilment restarted"
    guessed = Tokenizer()
    guessed("user=fulfilment connected")
    assert guessed("fulfilment restarted")[0] == "<person:1> restarted"


def test_the_name_of_a_column_decides_about_its_values():
    tokenizer = Tokenizer()
    assert tokenizer.field("CustomerName", "Bao Nguyen") == ("<person:1>", 1)
    assert tokenizer.field("user_id", "42") == ("<id:1>", 1)
    assert tokenizer.field("Operation", "POST orders") == ("POST orders", 0)
    assert tokenizer.field("Message", "mail to a@example.org") == ("mail to <email:1>", 1)
    assert tokenizer.field("UserName", "system") == ("system", 0)


@pytest.mark.parametrize("role", ["staff", "Employee", "scheduler", "SUPPORT"])
def test_a_role_in_a_column_of_people_stays_a_word_everywhere(role):
    tokenizer = Tokenizer()
    assert tokenizer.field("Caller", role)[0] == role
    text = f"Only {role} may cancel an order."
    assert tokenizer(text)[0] == text


def test_accounts_that_differ_in_a_digit_are_different_people():
    assert found("user=user1.x then user=user2.x") == "user=<person:1> then user=<person:2>"


def test_accents_do_not_hide_a_known_person():
    known = Tokenizer([Person("Zoltán Kovács")])
    assert known("KOVACS ZOLTAN, kovacs, Kovács")[0] == "<person:1>, <person:1>, <person:1>"


def test_tokenizing_twice_changes_nothing():
    for text, _ in LOGS + PROSE:
        once = found(text)
        assert found(once) == once


def test_large_logs_are_tokenized_in_reasonable_time():
    lines = "\n".join(
        f"2026-05-01T10:00:{n % 60:02} user=user{n % 500}.x order=o-{n} from 10.0.{n % 250}.7"
        for n in range(10_000)
    )
    # Its own time, because a computer that is busy with something else says nothing.
    start = time.thread_time()
    text, count = Tokenizer()(lines)
    assert count >= 20_000 and "user1.x" not in text
    assert time.thread_time() - start < 20


WORDS = "The shop support page is an example. Billing, legal and customer service answer. "


@pytest.mark.parametrize(
    "sender",
    [
        Person("support@shop.example"),
        Person("Shop Support", ("support@shop.example",)),
        Person("Customer Service", ("cs@shop.example",)),
        Person("Example Shop", ("no-reply@shop.example",)),
        Person("Billing"),
        Person("Legal Team", ("legal@shop.example",)),
        Person("help.desk@shop.example"),
    ],
)
def test_a_sender_that_is_no_person_hides_no_words(sender):
    text, _ = Tokenizer([sender])(WORDS + "support@shop.example wrote.")
    assert text.startswith(WORDS) and "@" not in text


@pytest.mark.parametrize(
    "person",
    [
        Person("klara.toth@shop.example"),
        Person("Tóth, Klára (Legal)", ("klara.toth@shop.example",)),
        Person("Klára Tóth [External]", ("legal@shop.example",)),
    ],
)
def test_a_person_is_known_from_an_address_or_a_directory_name(person):
    text, _ = Tokenizer([person])(f"{WORDS}Tóth said so, and klara.toth@shop.example agreed.")
    assert text.startswith(WORDS)
    assert "Tóth" not in text and "klara" not in text


def test_an_accent_that_is_a_character_of_its_own_hides_nobody():
    text, count = Tokenizer()(unicodedata.normalize("NFD", "Then Dóra Kovács said yes."))
    assert (text, count) == ("Then <person:1> said yes.", 1)


def test_a_rare_name_at_a_shared_address_is_hidden_as_a_whole():
    known = Tokenizer([Person("Bright Harbour", ("orders@harbour.example",))])
    text, _ = known("Then Bright Harbour said yes. It was a bright day in the harbour.")
    assert text == "Then <person:1> said yes. It was a bright day in the harbour."


@pytest.mark.parametrize(
    "address",
    [
        "ilona@mail.example",
        "i.varga+x@other.example",
        "info@varga.example",
        "varga.i%40mail.example",
    ],
)
def test_an_address_with_a_known_name_is_replaced_as_a_whole(address):
    known = Tokenizer([Person("Ilona Varga", ("ilona.varga@shop.example",))])
    assert known(f"from {address} today")[0] == found(f"from {address} today")
    assert known(f"from {address}, Ilona")[0] == "from <email:1>, <person:1>"
    # Her own address is one of her names.
    assert known("from ilona.varga@shop.example")[0] == "from <person:1>"


@pytest.mark.parametrize("login", ["zs.vass", "kissx", "x-ray7"])
def test_the_first_part_of_an_address_is_an_account(login):
    known = Tokenizer([Person("Xolani Kiss", (f"{login}@shop.example",))])
    assert known(f"Session of {login.upper()} ended.")[0] == "Session of <person:1> ended."


def test_an_ordinary_word_in_an_address_stays_readable():
    known = Tokenizer([Person("Xolani Kiss", ("storefront@shop.example",))])
    assert known("The storefront is slow.")[0] == "The storefront is slow."

import pytest

from turul.privacy import Tokenizer, contains_sensitive


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("from ada@example.com today", "from <email:1> today"),
        ("client 203.0.113.77 refused", "client <ip:1> refused"),
        ("peer fe80::1ff:fe23:4567:890a", "peer <ip:1>"),
        ("call +36 30 555 0199 now", "call <phone:1> now"),
        ("card 4111 1111 1111 1111.", "card <card:1>."),
        ("iban GB82 WEST 1234 5698 7654 32", "iban <iban:1>"),
        ("ssn 078-05-1120", "ssn <national_id:1>"),
        ("postgres://app:hunter2@db/x", "postgres://<secret>@db/x"),
        ("Password=abc123;Database=x", "Password=<secret>;Database=x"),
        ('{"client_secret": "a b c"}', '{"client_secret": <secret>}'),
        ("key AKIAIOSFODNN7EXAMPLE", "key <secret>"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig_nature", "<secret>"),
        (
            "a -----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY----- b",
            # The line breaks stay, so that the lines after it keep their numbers.
            "a <secret>\n\n b",
        ),
        ("a -----BEGIN PRIVATE KEY-----\nMIIE cut off", "a <secret>\n"),
    ],
)
def test_sensitive_values_become_tokens(text, expected):
    assert Tokenizer()(text)[0] == expected
    assert contains_sensitive(text)


@pytest.mark.parametrize(
    "text",
    [
        "version 10.0.19041.1 and v1.2.3.4",
        "2026-12-24T10:00:01.123Z took 0.42 s",
        "3fa85f64-5717-4562-b3fc-2c963f66afa6",
        "0123456789abcdef0123456789abcdef01234567",
        "order 1234567890123456",
        "token count: 12000 at 127.0.0.1:8080",
        "src/Payments/PaymentClient.cs:42",
        "<email:1> <secret>",
    ],
)
def test_ordinary_technical_text_is_left_alone(text):
    assert Tokenizer()(text) == (text, 0)


def test_equal_values_share_a_token_and_secrets_reveal_nothing():
    tokenizer = Tokenizer()
    assert tokenizer("Ada@Example.com and bob@example.com")[0] == "<email:1> and <email:2>"
    assert tokenizer("again ada@example.com")[0] == "again <email:1>"
    assert tokenizer("password=one1 password=two2")[0] == "password=<secret> password=<secret>"
    # Another question starts from nothing, so tokens cannot be joined across questions.
    assert Tokenizer()("bob@example.com")[0] == "<email:1>"

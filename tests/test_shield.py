"""Nothing reaches a model except through the shield."""

import copy
import json
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, ConfigDict

from lab.simulator import Simulator
from tests.models import Recorder, claude, copilot, gateway
from turul.errors import PrivacyViolation
from turul.inference.types import Completion, ModelError, Rejected, Usage
from turul.privacy import Cleared, Payload, Person, Shield
from turul.privacy.tokenizer import Tokenizer


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    word: str


class Model:
    """An adapter that remembers what it was given."""

    sdk = "anthropic"
    model = "claude-sonnet-5"

    def __init__(self, *answers):
        self.answers = list(answers) or [Completion('{"word":"yes"}', Usage(10, 2))]
        self.seen = []

    def complete(self, system, payload, schema):
        self.seen.append(payload)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_payload_holds_cleared_text_fixed_words_and_numbers():
    shield = Shield([Person("Bao Nguyen")], names=["orders-logs"])
    payload = shield.seal(
        {
            "question": shield.clear("Why did Bao Nguyen see an error?"),
            "evidence": [
                {"id": "e1", "source": "orders-logs", "lines": [1, 2.5], "whole": True},
                {"id": "e2", "text": shield.field("user_id", 42), "at": None},
            ],
        }
    )
    assert json.loads(payload.text) == {
        "question": "Why did <person:1> see an error?",
        "evidence": [
            {"id": "e1", "source": "orders-logs", "lines": [1, 2.5], "whole": True},
            {"id": "e2", "text": "<id:1>", "at": None},
        ],
    }
    assert payload.replaced == 2


@pytest.mark.parametrize(
    "content",
    [
        {"question": "raw text"},
        {"question": ["raw"]},
        {"question": b"raw"},
        {"question": datetime.now(UTC)},
        {"question": object()},
        {"Bao Nguyen": 1},
        {"nested": {"with space": 1}},
        {1: "e1"},
    ],
)
def test_anything_that_was_not_cleared_is_refused(content):
    with pytest.raises(PrivacyViolation) as error:
        Shield().seal(content)
    assert "raw" not in str(error.value) and "Bao" not in str(error.value)


def test_nobody_else_can_make_or_change_cleared_text():
    cleared = Shield().clear("hello")
    for kind in (Cleared, Payload):
        with pytest.raises(PrivacyViolation):
            kind(object(), "raw", 0)
    with pytest.raises(PrivacyViolation):
        cleared.text = "raw"
    with pytest.raises((PrivacyViolation, TypeError)):
        copy.copy(cleared).text = "raw"


def test_a_subclass_cannot_pretend_to_be_cleared():
    class Fake(Cleared):
        def __init__(self):
            pass

        text = "raw"
        replaced = 0

    with pytest.raises(PrivacyViolation):
        Shield().seal({"question": Fake()})


def test_text_that_cannot_be_checked_is_held_back(monkeypatch):
    def broken(self, text, style="text"):
        raise ValueError(f"cannot read {text}")

    monkeypatch.setattr(Tokenizer, "__call__", broken)
    with pytest.raises(PrivacyViolation) as error:
        Shield().clear("Bao Nguyen")
    assert "Bao" not in str(error.value) and error.value.__cause__ is None


def test_code_keeps_its_names_in_every_round():
    code = 'user_name = customer\nsend("a@example.org")'
    assert Shield().clear(code, "code").text == 'user_name = customer\nsend("<email:1>")'


def test_text_that_never_settles_is_held_back(monkeypatch):
    monkeypatch.setattr(Tokenizer, "__call__", lambda self, text, style="text": (text + "x", 1))
    with pytest.raises(PrivacyViolation):
        Shield().clear("a")


def test_people_are_known_for_the_whole_conversation():
    shield = Shield()
    assert shield.clear("Okonkwo has the same problem").text.startswith("Okonkwo")
    shield.learn([Person("Ngozi Okonkwo", ("nokonkwo",))])
    assert shield.clear("Okonkwo and nokonkwo").text == "<person:1> and <person:1>"


def test_a_token_can_be_looked_up_but_a_secret_cannot():
    shield = Shield([Person("Bao Nguyen", ("bao.nguyen",))])
    text = "bao.nguyen wrote to a@example.org from 203.0.113.77, password=hunter22"
    cleared = shield.clear(text).text
    assert cleared == "<person:1> wrote to <email:1> from <ip:1>, password=<secret>"
    assert (
        shield.resolve(cleared)
        == "Bao Nguyen wrote to a@example.org from 203.0.113.77, password=<secret>"
    )
    assert shield.resolve("<person:9> <email:0> <city:1>") == "<person:9> <email:0> <city:1>"


def test_a_key_that_spans_lines_keeps_their_number():
    key = "-----BEGIN PRIVATE KEY-----\nMIIE\nMIIF\n-----END PRIVATE KEY-----"
    cleared = Shield().clear(f"one\n{key}\nsix")
    assert cleared.text.splitlines()[5] == "six"
    assert "MIIE" not in cleared.text


def test_tokens_of_another_conversation_are_translated():
    shield = Shield([Person("Dana Fox")])
    assert shield.clear("Dana Fox, Dana").text == "<person:1>, <person:1>"
    known = shield.known
    shield.learn([Person("Bao Nguyen")])
    assert shield.known > known
    earlier = "<person:1> asked <person:2> and <person:2> asked <person:3> at <email:1>"
    translated = shield.translate(earlier, {"<person:1>": "<person:2>"}).text
    # The two that nobody can place anymore are new people, and never Dana Fox.
    first, second, third, fourth, email = (
        "<person:2>",
        "<person:3>",
        "<person:3>",
        "<person:4>",
        "<email:1>",
    )
    assert translated == f"{first} asked {second} and {third} asked {fourth} at {email}"
    assert shield.resolve("<person:3>") == "<person:3>"
    # Somebody who appears later does not get a number that is taken.
    shield.learn([Person("Ngozi Okonkwo")])
    assert shield.clear("Ngozi Okonkwo, x@example.org").text == "<person:5>, <email:2>"


def test_cutting_never_leaves_half_a_token():
    cleared = Shield().clear("mail a@example.org now")
    assert cleared.text == "mail <email:1> now"
    assert [cleared.cut(length).text for length in (4, 7, 13, 14, 99)] == [
        "mail",
        "mail ",
        "mail ",
        "mail <email:1>",
        "mail <email:1> now",
    ]
    assert Shield().clear("a\nb\nc").lines(2, 3).text == "b\nc"


def test_the_gateway_accepts_only_payloads():
    model = Model()
    ask, _ = gateway({"main": model})
    for wrong in ("raw", Shield().clear("cleared, but no payload"), {"question": "raw"}):
        with pytest.raises(PrivacyViolation):
            ask.step("main", "ask", "Answer.", wrong, Reply)
    assert not model.seen
    payload = Shield().seal({"question": Shield().clear("Is it open?")})
    assert ask.step("main", "ask", "Answer.", payload, Reply) == Reply(word="yes")
    assert model.seen == ['{"question":"Is it open?"}']


def test_steps_are_recorded_and_only_certain_failures_are_repeated():
    recorder = Recorder()
    model = Model(
        Rejected("busy", temporary=True),
        Completion('{"word":"yes"}', Usage(10, 2)),
        ModelError("the connection to the model was lost"),
        Completion('{"other":1}', Usage(1, 1)),
        Completion("", Usage(1, 1), "the model declined to answer"),
    )
    ask, _ = gateway({"main": model}, recorder)
    payload = Shield().seal({})
    assert ask.step("main", "ask", "Answer.", payload, Reply).word == "yes"
    for message in ("lost", "contract", "declined"):
        with pytest.raises(ModelError, match=message):
            ask.step("main", "ask", "Answer.", payload, Reply)
    assert [row["status"] for row in recorder.rows] == [
        "failed",
        "completed",
        "unknown",
        "completed",
        "completed",
    ]
    assert {row["phase"] for row in recorder.rows} == {"ask"}


def test_a_text_is_stale_once_a_name_in_it_is_known():
    shield = Shield()
    early, other = shield.clear("zelmira asked"), shield.clear("nobody asked")
    since = shield.known
    assert not shield.stale(early, since)
    shield.learn([Person("Zelmira Quortz", ("zelmira",))])
    assert shield.stale(early, since) and not shield.stale(other, since)
    assert not shield.stale(shield.clear("zelmira asked"), since)
    assert not shield.stale(early, shield.known)


def test_two_conversations_can_tell_that_a_token_is_the_same_value():
    old, new = Shield(), Shield()
    said = old.clear("Anna Kovács wrote to a@example.org from 203.0.113.7, password=hunter22")
    assert said.text == "<person:1> wrote to <email:1> from <ip:1>, password=<secret>"
    marks = old.marks(b"key", [said.text, "<person:1>"])
    # A secret leaves no trace, and the marks say nothing without the key.
    assert set(marks) == {"<person:1>", "<email:1>", "<ip:1>"}
    assert "kov" not in str(marks).casefold()
    assert old.marks(b"other", [said.text])["<email:1>"] != marks["<email:1>"]

    new.clear("Bao Nguyen, b@example.org, a@example.org")
    new.learn([Person("KOVACS, ANNA")])
    same = new.same([b"new", b"key"], marks)
    assert same == {"<person:1>": "<person:2>", "<email:1>": "<email:2>"}
    assert new.same([b"new"], marks) == {}
    assert new.original("<email:2>") == "a@example.org"
    # What is not known here gets a token that nothing else has.
    assert new.translate(said.text, same).text == (
        "<person:2> wrote to <email:2> from <ip:1>, password=<secret>"
    )
    assert new.clear("203.0.113.9").text == "<ip:2>"


def test_a_given_name_alone_is_not_taken_for_a_certain_person():
    old, new = Shield(), Shield()
    marks = old.marks(b"key", [old.clear("Anna Kovács and later Anna").text])
    new.clear("Anna Nguyen")
    assert new.same([b"key"], marks) == {}


CANARIES = ("Bao Nguyen", "bao.nguyen", "bao@customer.example", "203.0.113.77", "hunter22")


@pytest.mark.parametrize("adapter", [claude, copilot])
def test_canaries_never_leave_through_either_sdk(adapter):
    simulator = Simulator()
    ask, _ = gateway({"main": adapter(simulator)})
    shield = Shield([Person("Bao Nguyen", ("bao.nguyen",))])
    payload = shield.seal(
        {
            "question": shield.clear("What happened to Bao Nguyen?"),
            "evidence": [
                shield.clear("user=bao.nguyen from 203.0.113.77 password=hunter22"),
                shield.clear('mail("bao@customer.example"); // Bao Nguyen', "code"),
                shield.field("Customer", "Bao Nguyen"),
            ],
        }
    )
    with pytest.raises(ModelError):
        # The simulated model does not know this contract. What it was sent is what counts.
        ask.step("main", "ask", "Answer.", payload, Reply)
    sent = [
        request.body.decode() for request in simulator.requests if b"What happened" in request.body
    ]
    assert len(sent) == 1 and "<person:1>" in sent[0]
    assert not [canary for canary in CANARIES if canary.casefold() in sent[0].casefold()]

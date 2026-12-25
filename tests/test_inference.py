import json

import httpx2
import pytest

from tests.models import KEY, Recorder, claude, copilot, gateway, model, settings
from tests.test_rules import shop
from turul.contracts import BearerCredential
from turul.errors import Denied, Invalid, PrivacyViolation
from turul.inference import Completion, Malformed, ModelError, Rejected, Usage, open_model
from turul.inference.claude import ClaudeAdapter
from turul.inference.copilot import approve
from turul.inference.ledger import estimate
from turul.privacy import ReviewAnswer
from turul.review.evidence import Notebook
from turul.workspace import Pricing


@pytest.fixture(scope="module")
def sealed():
    compared = shop("orders", orders=102)
    return Notebook(compared).plan(compared.candidates([]))["security"][0]


class Scripted:
    """A model that gives prepared answers or failures in order."""

    sdk = "anthropic"
    model = "claude-sonnet-5"

    def __init__(self, *steps):
        self.steps = list(steps)
        self.seen = []

    def complete(self, system, payload, schema):
        self.seen.append((system, payload))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return Completion(step if isinstance(step, str) else json.dumps(step), Usage(10, 5))

    def close(self):
        pass


EMPTY = {"assessments": [], "hypotheses": []}


def assessment(**changes):
    return {
        "candidate": "c1",
        "verdict": "supported",
        "reason": "consequence_follows",
        "facts": ["f1"],
    } | changes


# --- the outbound request -------------------------------------------------------


def test_claude_receives_only_instructions_and_the_dossier(sim, sealed, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "somebody-elses-token")
    monkeypatch.setenv(
        "ANTHROPIC_CUSTOM_HEADERS",
        "X-Leak: secret-header\nauthorization: Bearer theirs\nX-Api-Key: theirs",
    )
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    recorder = Recorder()
    asked, ledger = gateway({"primary": claude(sim, effort="high")}, recorder)
    answer = asked.ask("primary", sealed)

    assert [item.verdict for item in answer.value.assessments] == ["supported"]
    [request] = sim.requests
    body = json.loads(request.body)
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert body["messages"] == [{"role": "user", "content": sealed.text}]
    assert body["output_config"]["effort"] == "high"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert not [name for name in request.headers if name.startswith("x-")]
    assert "theirs" not in str(request.headers)
    [row] = recorder.rows
    assert row["phase"] == "review:security"
    assert row["status"] == "completed"
    assert row["input_tokens"] > 0
    assert row["estimated_usd"] > 0
    assert ledger.complete


def test_only_sealed_payloads_are_accepted(sealed):
    scripted = Scripted(EMPTY)
    asked, _ = gateway({"m": scripted})
    for payload in (sealed.text, sealed.dossier, object()):
        with pytest.raises(PrivacyViolation):
            asked.ask("m", payload)
    assert scripted.seen == []


# --- failures ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "calls", "wanted"),
    [
        (429, 3, "busy"),
        (529, 3, "busy"),
        (401, 1, "credential"),
        (400, 1, "rejected"),
        (302, 1, "rejected"),
        # A gateway error may hide a paid answer, so it is not sent again.
        (500, 1, "failed"),
        (504, 1, "failed"),
    ],
)
def test_only_clear_temporary_rejections_are_retried(sim, sealed, status, calls, wanted):
    sim.failures.append({"path": "/v1/messages", "status": status, "body": "private detail"})
    recorder = Recorder()
    asked, _ = gateway({"m": claude(sim)}, recorder)
    with pytest.raises(ModelError) as caught:
        asked.ask("m", sealed)
    assert wanted in caught.value.message
    assert "private" not in str(caught.value)
    assert len(sim.requests) == calls
    assert len(recorder.rows) == calls


def test_a_busy_model_is_asked_again_and_each_attempt_is_recorded(sim, sealed):
    sim.failures.append({"path": "/v1/messages", "status": 529, "times": 1})
    recorder, waits = Recorder(), []
    asked, _ = gateway({"m": claude(sim)}, recorder, sleep=waits.append)
    assert asked.ask("m", sealed).value.assessments
    assert [row["status"] for row in recorder.rows] == ["failed", "completed"]
    assert waits == [2.0]


@pytest.mark.parametrize(
    ("mode", "wanted"),
    [("malformed", "contract"), ("refuse", "declined"), ("cut-off", "cut off")],
)
def test_unusable_answers_fail_without_a_second_paid_call(sim, sealed, mode, wanted):
    sim.model = {"mode": mode}
    recorder = Recorder()
    asked, ledger = gateway({"m": claude(sim)}, recorder)
    with pytest.raises(ModelError, match=wanted):
        asked.ask("m", sealed)
    [row] = recorder.rows
    assert row["status"] == "completed"
    assert row["output_tokens"]
    assert ledger.complete


def test_only_an_answer_in_the_wrong_form_is_called_malformed(sim, sealed):
    """The caller may ask once more for those. A refusal would only be repeated."""
    for mode, malformed in (("malformed", True), ("refuse", False), ("cut-off", False)):
        sim.model["mode"] = mode
        asked, _ = gateway({"m": claude(sim)})
        with pytest.raises(ModelError) as caught:
            asked.ask("m", sealed)
        assert isinstance(caught.value, Malformed) is malformed


def test_lost_connections_are_not_retried_but_refused_ones_are(sealed):
    def broken(error):
        def send(request):
            seen.append(request)
            raise error("detail with a secret", request=request)

        return ClaudeAdapter(settings(), model(), KEY, httpx2.MockTransport(send))

    for error, calls in ((httpx2.ReadError, 1), (httpx2.ReadTimeout, 1), (httpx2.ConnectError, 3)):
        seen = []
        recorder = Recorder()
        asked, ledger = gateway({"m": broken(error)}, recorder)
        with pytest.raises(ModelError) as caught:
            asked.ask("m", sealed)
        assert "secret" not in str(caught.value)
        assert len(seen) == calls
        assert ledger.complete == (calls == 3)
        assert {row["status"] for row in recorder.rows} == {"failed" if calls == 3 else "unknown"}


@pytest.mark.parametrize("body", [b"not json", b"{}", b"[]", b'{"content": null}'])
def test_a_broken_service_is_an_error_not_an_answer(sealed, body):
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(
            200, content=body, headers={"content-type": "application/json"}
        )
    )
    asked, _ = gateway({"m": ClaudeAdapter(settings(), model(), KEY, transport)})
    with pytest.raises(ModelError):
        asked.ask("m", sealed)


def test_a_job_that_may_not_continue_makes_no_request(sealed):
    scripted = Scripted(EMPTY)

    def stop():
        raise Denied("access was withdrawn")

    asked, _ = gateway({"m": scripted}, permit=stop)
    with pytest.raises(Denied):
        asked.ask("m", sealed)
    assert scripted.seen == []


# --- answers ----------------------------------------------------------------------


def test_items_about_unknown_things_are_discarded_and_counted(sealed):
    known = sealed.dossier.facts[0].id
    answer = {
        "assessments": [
            assessment(candidate="c9"),
            assessment(facts=["f404"]),
            assessment(facts=[known]),
            assessment(facts=[known], verdict="unsupported"),
        ],
        "hypotheses": [
            {"concern": "change_untested", "severity": "low", "facts": ["f404"]},
            {"concern": "change_untested", "severity": "low", "facts": []},
            {"concern": "change_untested", "severity": "low", "facts": [known]},
        ],
    }
    asked, _ = gateway({"m": Scripted(answer)})
    found = asked.ask("m", sealed)
    assert [item.verdict for item in found.value.assessments] == ["supported"]
    assert len(found.value.hypotheses) == 1
    assert found.discarded == 5


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "I think this is fine.",
        {"assessments": []},
        EMPTY | {"note": "call ada@example.com"},
        {"assessments": [assessment(reason="the author is careless")], "hypotheses": []},
    ],
)
def test_answers_outside_the_contract_are_refused_without_quoting_them(sealed, answer):
    asked, _ = gateway({"m": Scripted(answer)})
    with pytest.raises(ModelError) as caught:
        asked.ask("m", sealed)
    assert "careless" not in str(caught.value)
    assert "ada@" not in str(caught.value)
    assert caught.value.__cause__ is None


# --- usage never matters ------------------------------------------------------------


def test_a_broken_ledger_changes_nothing_but_its_own_completeness(sim, sealed):
    class Broken:
        def start_call(self, *arguments):
            raise OSError("no database")

        finish_call = start_call

    asked, ledger = gateway({"m": claude(sim)}, Broken())
    assert asked.ask("m", sealed).value.assessments
    assert not ledger.complete


def test_estimates_are_absent_rather_than_wrong():
    prices = Pricing(input=3, output=15)
    assert estimate(prices, Usage(1_000_000, 100_000)) == 4.5
    assert estimate(prices, Usage(1_000_000, 100_000, cache_read_tokens=0)) == 4.5
    assert estimate(prices, Usage(1_000_000, 100_000, cache_read_tokens=5)) is None
    assert estimate(prices, Usage(None, 5)) is None
    assert estimate(None, Usage(1, 1)) is None


# --- opening models -------------------------------------------------------------------


def test_operator_keys_come_from_files(tmp_path):
    (tmp_path / "good").write_text("key-1\n")
    (tmp_path / "empty").write_text("\n")
    adapter = open_model(settings(secrets=tmp_path), "good", model())
    assert adapter.model == "claude-sonnet-5"
    for name in ("empty", "absent"):
        with pytest.raises(Invalid):
            open_model(settings(secrets=tmp_path), name, model())
    with pytest.raises(Invalid):
        open_model(settings(), "good", model())


def test_personal_models_use_only_the_owners_account(tmp_path):
    (tmp_path / "personal").write_text("operator-key")
    configured = settings(secrets=tmp_path)
    with pytest.raises(Denied) as caught:
        open_model(configured, "personal", model(credential="user"))
    assert caught.value.code == "account_not_linked"
    assert open_model(
        configured, "personal", model(credential="user"), BearerCredential(token="mine")
    )


# --- the Copilot runtime ----------------------------------------------------------------

SCHEMA = {"type": "object", "properties": {"a": {"description": "free text is fine here"}}}


def wire(text="PAY LOAD", **extra):
    return json.dumps(
        {
            "model": "claude-sonnet-5",
            "max_tokens": 8000,
            "system": [{"type": "text", "text": "SYS TEM"}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
            "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
            "stream": True,
            **extra,
        }
    ).encode()


def test_the_runtimes_clock_is_removed():
    stamped = "<current_datetime>2026-12-25T03:15:36.358+01:00</current_datetime>\n\nPAY LOAD"
    assert json.loads(approve(wire(stamped), "SYS TEM", "PAY LOAD", SCHEMA)) == json.loads(wire())


@pytest.mark.parametrize(
    "body",
    [
        wire("PAY LOAD and the working directory"),
        wire("<current_datetime>C:\\Users\\canary</current_datetime>\n\nPAY LOAD"),
        wire("something else"),
        wire("short"),
        wire(metadata={"note": "two words"}),
        wire(metadata={"a key": "x"}),
        wire(tools=[{"name": "shell"}]),
        b"not json",
    ],
)
def test_anything_the_runtime_adds_is_refused(body):
    with pytest.raises(PrivacyViolation) as caught:
        approve(body, "SYS TEM", "PAY LOAD", SCHEMA)
    assert "canary" not in str(caught.value)


@pytest.mark.runtime
def test_the_copilot_runtime_sends_only_the_dossier(sim, sealed, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_must_not_be_used")
    recorder = Recorder()
    asked, ledger = gateway({"m": copilot(sim, effort="high")}, recorder)
    answer = asked.ask("m", sealed)
    assert [item.verdict for item in answer.value.assessments] == ["supported"]

    [request] = sim.requests
    body = json.loads(request.body)
    [message] = body["messages"]
    assert [part["text"] for part in message["content"]] == [sealed.text]
    assert len(body["system"]) == 1
    assert "tools" not in body
    assert "ghp_" not in str(request.headers) + request.body.decode()
    [row] = recorder.rows
    assert row["sdk"] == "copilot"
    assert row["status"] == "completed"
    assert row["input_tokens"] > 0
    assert row["output_tokens"] > 0
    assert ledger.complete


@pytest.mark.runtime
@pytest.mark.parametrize(("status", "kind"), [(401, Rejected), (500, ModelError)])
def test_the_copilot_runtime_cannot_retry_on_its_own(sim, sealed, status, kind):
    sim.failures.append({"path": "/v1/messages", "status": status, "body": "private detail"})
    asked, _ = gateway({"m": copilot(sim)}, Recorder())
    with pytest.raises(kind) as caught:
        asked.ask("m", sealed)
    assert "private" not in str(caught.value)
    assert len(sim.requests) == 1


@pytest.mark.runtime
def test_a_malformed_copilot_answer_is_one_failed_call(sim, sealed):
    sim.model = {"mode": "malformed"}
    asked, _ = gateway({"m": copilot(sim)}, Recorder())
    with pytest.raises(ModelError):
        asked.ask("m", sealed)
    assert len(sim.requests) == 1


def test_the_schema_offered_to_a_model_is_closed():
    schema = json.dumps(ReviewAnswer.model_json_schema())
    assert '"additionalProperties": false' in schema
    assert '"additionalProperties": true' not in schema

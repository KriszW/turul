"""The controls people use to break the simulated systems, and to repair them."""

import sys

import httpx
import pytest

from lab import __main__ as command


@pytest.fixture
def control(sim):
    with sim.client() as client:
        yield lambda action, **body: client.post(f"{sim.base_url}/control/{action}", json=body)


def test_everything_can_be_repaired_whatever_was_broken(sim, control):
    assert control("fail", path=".", status=503).status_code == 200
    with sim.client() as client:
        assert client.get(f"{sim.base_url}/github/user").status_code == 503
        assert control("recover").status_code == 200
        assert client.get(f"{sim.base_url}/github/user").status_code != 503


@pytest.mark.parametrize(
    "rule",
    [
        {"status": 503},
        {"path": "", "status": 503},
        {"path": "(", "status": 503},
        {"path": 5, "status": 503},
        {"path": "^/jira"},
        {"path": "^/jira", "delay": "slow"},
    ],
)
def test_a_failure_that_cannot_work_is_refused(sim, control, rule):
    assert control("fail", **rule).status_code == 400
    assert not sim.failures


@pytest.mark.parametrize(
    ("action", "body", "named"),
    [
        ("deny", {"user": "mallory", "resource": "orders"}, "alice, bob, eve"),
        ("deny", {"user": "alice", "resource": "order"}, "orders"),
        ("sign-out", {}, "alice, bob, eve"),
        ("model", {"mode": "refused"}, "refuse"),
    ],
)
def test_a_wrong_value_is_refused_with_the_right_ones(control, action, body, named):
    answer = control(action, **body)
    assert answer.status_code == 400
    assert named in answer.json()["message"]


def test_controlling_a_lab_that_does_not_run_says_how_to_start_it(monkeypatch, tmp_path, capsys):
    arguments = ["lab", "--state", str(tmp_path), "control", "recover"]
    monkeypatch.setattr(sys, "argv", arguments)
    assert command.main() == 1
    assert "python -m lab up" in capsys.readouterr().err


def test_a_refusal_of_the_server_is_told_in_one_line(monkeypatch, tmp_path, capsys):
    def refused(_):
        request = httpx.Request("POST", "https://127.0.0.1:9444/v1/questions")
        httpx.Response(403, text="link an account first", request=request).raise_for_status()

    monkeypatch.setattr(command, "_check", refused)
    monkeypatch.setattr(sys, "argv", ["lab", "--state", str(tmp_path), "check"])
    assert command.main() == 1
    assert capsys.readouterr().err == "lab: /v1/questions answered 403: link an account first\n"

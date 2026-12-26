"""What every HTTP request goes through, without any endpoint behind it."""

import asyncio
import json
import logging

import pytest

from turul import boundary
from turul.boundary import Boundary
from turul.errors import Unauthenticated, Unavailable
from turul.identity import Principal

ALICE = Principal(issuer="https://id.test", audience="turul", subject="alice", method="oidc")


def authenticate(header):
    if header == "Bearer good":
        return ALICE
    if header == "Bearer later":
        raise Unavailable("the sign-in service is not available")
    raise Unauthenticated("sign in first")


class Call:
    """One request against the boundary, recording how much of its body was read."""

    def __init__(self, app=None, path="/v1/things", token="good", chunks=(b"",), hang=False):
        self.app, self.chunks, self.hang = app or self.echo, [*chunks], hang
        self.reads, self.sent, self.reached = 0, [], None
        headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
        self.scope = {"type": "http", "method": "POST", "path": path, "headers": headers}

    async def echo(self, scope, receive, send):
        self.reached = (scope.get("state", {}).get("principal"), (await receive())["body"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive(self):
        self.reads += 1
        if not self.chunks:
            if self.hang:
                await asyncio.sleep(60)
            return {"type": "http.disconnect"}
        body = self.chunks.pop(0)
        more = bool(self.chunks) or self.hang
        return {"type": "http.request", "body": body, "more_body": more}

    async def send(self, message):
        self.sent.append(message)

    def run(self):
        asyncio.run(Boundary(self.app, authenticate)(self.scope, self.receive, self.send))
        if not self.sent:
            return None, None, {}
        headers = {name.decode(): value.decode() for name, value in self.sent[0]["headers"]}
        body = json.loads(b"".join(m.get("body", b"") for m in self.sent[1:]))
        return self.sent[0]["status"], body, headers


def test_the_person_and_the_whole_body_reach_the_endpoint():
    call = Call(chunks=[b"one ", b"two"])
    status, _, headers = call.run()
    assert status == 200 and call.reached == (ALICE, b"one two")
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert len(headers["x-request-id"]) == 32


@pytest.mark.parametrize("token", [None, "bad"])
def test_a_body_is_not_read_before_the_caller_is_known(token):
    call = Call(token=token, chunks=[b"x" * 1000])
    status, body, headers = call.run()
    assert (status, body["error"]["code"]) == (401, "unauthenticated")
    assert headers["www-authenticate"] == "Bearer"
    assert call.reads == 0 and call.reached is None


def test_a_sign_in_service_that_is_down_is_not_a_wrong_token():
    assert Call(token="later").run()[0] == 503


@pytest.mark.parametrize("path", ["/health", "/ready", "/v1/auth"])
def test_open_paths_need_no_person_and_get_none(path):
    call = Call(path=path, token=None)
    assert call.run()[0] == 200 and call.reached == (None, b"")


@pytest.mark.parametrize("path", ["/v1/auth/", "/health/x", "//health", "/V1/auth"])
def test_paths_that_only_resemble_open_ones_are_closed(path):
    assert Call(path=path, token=None).run()[0] == 401


def test_large_bodies_are_refused_as_soon_as_the_limit_is_passed(monkeypatch):
    monkeypatch.setattr(boundary, "SMALL_BODY", 10)
    monkeypatch.setattr(boundary, "MAX_BODY", 25)
    call = Call(chunks=[b"x" * 8] * 6)
    status, body, _ = call.run()
    assert (status, body["error"]["code"]) == (413, "too_large")
    assert call.reads == 2 and call.reached is None
    for path in ("/v1/lookups", "/v1/agents/lookups"):
        assert Call(path=path, chunks=[b"x" * 8] * 3).run()[0] == 200
        assert Call(path=path, chunks=[b"x" * 8] * 4).run()[0] == 413


def test_a_body_that_never_ends_is_given_up(monkeypatch):
    monkeypatch.setattr(boundary, "BODY_SECONDS", 0.05)
    call = Call(chunks=[b"x"], hang=True)
    assert call.run()[0] == 408 and call.reached is None


def test_a_caller_who_hangs_up_gets_no_answer_and_causes_nothing():
    call = Call(chunks=[])
    assert call.run()[0] is None and call.reached is None


def test_unexpected_errors_are_not_described_to_the_caller(caplog):
    async def broken(scope, receive, send):
        raise RuntimeError("password=hunter2")

    with caplog.at_level(logging.INFO):
        status, body, headers = Call(broken).run()
    assert (status, body["error"]["code"]) == (500, "internal")
    assert "hunter2" not in json.dumps(body)
    failed = next(r for r in caplog.records if r.levelno == logging.ERROR)
    assert failed.request == headers["x-request-id"] and failed.kind == "RuntimeError"
    assert "hunter2" not in caplog.text


def test_requests_are_logged_by_template(caplog):
    async def routed(scope, receive, send):
        scope["route"] = type("Route", (), {"path": "/v1/things/{name}"})()
        await send({"type": "http.response.start", "status": 204})
        await send({"type": "http.response.body", "body": b"{}"})

    with caplog.at_level(logging.INFO):
        Call(routed, path="/v1/things/secret-name").run()
        Call(path="/v1/things/secret-name", token=None).run()
    found = [(r.route, r.status, r.method) for r in caplog.records if r.msg == "request"]
    assert found == [("/v1/things/{name}", 204, "POST"), ("unmatched", 401, "POST")]
    assert "secret-name" not in str([vars(r) for r in caplog.records])

"""Real API and worker processes against disposable stores and simulated HTTPS services."""

import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
import trustme
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = pytest.mark.skipif(
    not os.getenv("TURUL_TEST_POSTGRES"), reason="disposable databases required"
)
CANARY = "private-person@example.invalid"


def check_runtime_restrictions():
    import psycopg
    from pymongo.errors import OperationFailure

    from turul.store import Store

    db = Store(os.environ["TURUL_TEST_POSTGRES"], os.environ["TURUL_TEST_MONGO"])
    try:
        db.initialize()
        for statement in (
            "UPDATE usage SET phase=phase WHERE false",
            "DELETE FROM usage WHERE false",
            "DELETE FROM reviews WHERE false",
            "CREATE TABLE public.forbidden (id int)",
            "CREATE SCHEMA forbidden",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.sql() as conn:
                conn.execute(statement)
        with pytest.raises(OperationFailure) as denied:
            db.docs.database.unrelated.find_one({})
        assert denied.value.code == 13
        with pytest.raises(OperationFailure) as denied:
            db.docs.delete_one({"snapshot": "forbidden"})
        assert denied.value.code == 13
    finally:
        db.mongo.close()


@pytest.fixture
def upstream(tmp_path):
    with simulated_services(tmp_path) as services:
        yield services


@contextmanager
def simulated_services(tmp_path, host="127.0.0.1", bind="127.0.0.1", port=0, origin=None):
    private = generate_private_key(65537, 2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    state = {"mode": "ok", "calls": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, payload, status=200):
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path)
            if path.path == "/keys":
                return self.reply({"keys": [{**jwk, "kid": "test", "use": "sig"}]})
            if (
                state["mode"] == "revoked"
                or self.headers.get("Authorization") != "Bearer fixture-user"
            ):
                return self.reply({}, 403)
            if path.path == "/rest/api/3/issue/AB-12":
                return self.reply(
                    {
                        "key": "AB-12",
                        "fields": {
                            "summary": CANARY,
                            "updated": "today",
                            "status": {"name": "open"},
                        },
                    }
                )
            if path.path == "/api/v1/query":
                return self.reply(
                    {
                        "status": "success",
                        "data": {
                            "resultType": "vector",
                            "result": [{"metric": {}, "value": [1700000000, "34"]}],
                        },
                    }
                )
            if path.path.endswith("/commits"):
                return self.reply([{"sha": parse_qs(path.query)["sha"][0]}])
            if path.path.endswith("/contents/order.cs"):
                if (
                    state["mode"] == "malformed_source"
                    and parse_qs(path.query)["ref"][0] == "b" * 40
                ):
                    return self.reply(b"public record Order(")
                typ = "int" if parse_qs(path.query)["ref"][0] == "a" * 40 else "string"
                return self.reply(f"public record Order({typ} Id); // {CANARY}".encode())
            if path.path.endswith("/contents/client.ts"):
                if state["mode"] == "partial":
                    return self.reply(b"")
                return self.reply(b"function show(order: Order) { print(order.Id); }")
            self.reply({}, 404)

        def do_POST(self):
            if (
                self.path != "/v1/messages"
                or self.headers.get("Authorization") != "Bearer fixture-model"
            ):
                return self.reply({}, 403)
            data = self.rfile.read(int(self.headers["Content-Length"]))
            state["calls"].append(data.decode())
            decision = '{"accepted":[0]}'
            if state["mode"] == "bad":
                decision = CANARY
            if state["mode"] == "reject" and b"Challenge" in data:
                decision = '{"accepted":[]}'
            if state["mode"] == "lose_after_review" or (
                state["mode"] == "lose_after_verify" and b"Challenge" in data
            ):
                state["mode"] = "revoked"
            self.reply(
                {
                    "id": uuid4().hex,
                    "type": "message",
                    "model": "test",
                    "role": "assistant",
                    "content": [{"type": "text", "text": decision}],
                    "stop_reason": "end_turn",
                    "usage": {
                        "input_tokens": 72,
                        "output_tokens": 12,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                }
            )

    ca = trustme.CA()
    ca.cert_pem.write_to_path(tmp_path / "ca.pem")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert(host).configure_cert(ctx)
    with ThreadingHTTPServer((bind, port), Handler) as service:
        service.socket = ctx.wrap_socket(service.socket, server_side=True)
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield origin or f"https://{host}:{service.server_port}", private, state
        finally:
            service.shutdown()
            thread.join()


@contextmanager
def process(env, *command):
    with subprocess.Popen([sys.executable, "-m", *command], env=env) as proc:
        try:
            yield proc
        finally:
            proc.terminate()
            proc.wait(timeout=15)


async def agent_evidence(client_env, job, *, denied=False):
    params = StdioServerParameters(command=sys.executable, args=["-m", "turul.mcp"], env=client_env)
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        response = await session.call_tool("review_evidence", {"review_id": job})
        assert response.isError == denied
        text = response.model_dump_json()
        assert all(word not in text for word in (CANARY, "client.ts", "order.cs", "fixture-user"))
        assert ("changed_field_type" in text) != denied


def test_delegated_two_repo_review_and_recovery(tmp_path, upstream):
    restricted = os.getenv("TURUL_SCHEMA") == "preprovisioned"
    if restricted:
        check_runtime_restrictions()
    origin, key, state = upstream
    subject = uuid4().hex
    sources = {
        "orders": ("github", {"owner": "app", "repo": "orders", "paths": ["order.cs"]}),
        "buyer": ("github", {"owner": "app", "repo": "buyer", "paths": ["client.ts"]}),
        "work": ("jira", {"issue": "AB-12"}),
        "metric": ("prometheus", {"job": "orders", "metric": "requests"}),
    }
    config = {
        "version": 1,
        "providers": {
            name: {"kind": kind, "options": opts, "endpoint": origin, "revision": "c" * 40}
            for name, (kind, opts) in sources.items()
        },
        "profiles": {
            "default": {
                "primary": "orders",
                "related": ["buyer"],
                "context": ["work", "metric"],
                "reviewers": ["model"],
                "verifier": "model",
            }
        },
        "models": {"model": {"provider": "anthropic", "model": "test"}},
    }
    (tmp_path / "turul.yaml").write_text(json.dumps(config))
    grants = tmp_path / "grants.json"
    grant = {
        "profiles": ["default"],
        "providers": dict.fromkeys(sources, "fixture-user"),
        "models": {"model": "fixture-model"},
    }
    accounts = {
        "issuer": origin,
        "audience": "turul",
        "jwks": origin + "/keys",
        "accounts": {subject: grant},
    }
    grants.write_text(json.dumps(accounts))
    env = {
        **os.environ,
        "TURUL_CONTEXT": str(tmp_path),
        "TURUL_GRANTS": str(grants),
        "TURUL_CA_FILE": str(tmp_path / "ca.pem"),
        "TURUL_ANTHROPIC_URL": origin,
        "TURUL_MODE": "production" if restricted else "development",
        "TURUL_ALLOWED_ORIGINS": origin,
        "TURUL_MONGO": os.environ["TURUL_TEST_MONGO"],
        "TURUL_POSTGRES": os.environ["TURUL_TEST_POSTGRES"],
        "TURUL_USD_PER_MILLION": '{"test":{"input_tokens":1,"output_tokens":2}}',
    }

    def token(**updates):
        claims = {
            "iss": origin,
            "sub": subject,
            "aud": "turul",
            "iat": int(time.time()),
            "exp": int(time.time()) + 240,
        }
        return "Bearer " + jwt.encode(
            {**claims, **updates}, key, algorithm="RS256", headers={"kid": "test"}
        )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (
        process(env, "uvicorn", "turul.api:app", "--port", str(port), "--no-access-log") as api,
        httpx.Client(base_url=f"http://127.0.0.1:{port}/v1/", trust_env=False, timeout=15) as http,
    ):
        for _ in range(200):
            assert api.poll() is None
            try:
                if http.get("me").status_code == 401:
                    break
            except httpx.ConnectError:
                time.sleep(0.1)
        for wrong in (token(exp=1), token(sub="unknown"), token(aud="other")):
            assert http.get("me", headers={"Authorization": wrong}).status_code == 403
        http.headers["Authorization"] = token()
        assert http.get("me").json()["sub"] == subject
        assert http.get(http.base_url.join("/openapi.json")).status_code == (
            404 if restricted else 200
        )
        profiles = http.get("profiles").raise_for_status()
        assert profiles.json()[0]["related"] == ["buyer"]
        assert "fixture-user" not in profiles.text and origin not in profiles.text
        client_env = {
            "TURUL_URL": f"http://127.0.0.1:{port}",
            "TURUL_TOKEN": http.headers["Authorization"].removeprefix("Bearer "),
        }
        binary = os.getenv("TURUL_TEST_CLI")

        def cli(*args, denied=False):
            result = subprocess.run(
                [binary, *args],
                env=client_env,
                check=False,
                capture_output=True,
                text=True,
                timeout=40,
            )
            assert client_env["TURUL_TOKEN"] not in result.stdout + result.stderr
            if denied:
                assert result.returncode and "HTTP 403" in result.stderr and not result.stdout
                return
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)

        def submit():
            if binary:
                return cli("review", "--base", "a" * 40, "--head", "b" * 40)["id"]
            return (
                http.post("reviews", json={"base": "a" * 40, "head": "b" * 40})
                .raise_for_status()
                .json()["id"]
            )

        def wait(job):
            for _ in range(200):
                data = http.get("reviews/" + job).raise_for_status().json()
                if data["status"] in {"failed", "completed"}:
                    return data
                time.sleep(0.15)
            pytest.fail("Worker did not finish")

        queued = submit()
        ready = http.base_url.join("/ready")
        assert http.get(ready).status_code == 503
        state["mode"] = "revoked"
        with process(env, "turul.worker"):
            assert wait(queued)["status"] == "failed"
            assert http.get(ready).status_code == 200
            assert not state["calls"]
            state["mode"] = "malformed_source"
            incomplete = wait(submit())["result"]
            assert incomplete["unparsed_files"]["head"] == ["orders/order.cs"]
            assert not incomplete["findings"] and not state["calls"]
            state["mode"] = "bad"
            failed = wait(submit())
            assert failed["status"] == "failed" and CANARY not in str(failed)
            assert len(state["calls"]) == 1
            state["mode"] = "reject"
            assert not wait(submit())["result"]["findings"]
            state["mode"] = "ok"
            job = submit()
            result = wait(job)["result"]
            assert result["findings"][0]["rule"] == "changed_field_type"
            assert result["live_context"]["work"][0]["title"] == CANARY
            assert result["live_context"]["metric"][0]["value"] == 34
            assert len(state["calls"]) == 5
            for data in state["calls"]:
                assert not any(
                    word in data
                    for word in [CANARY, "order.cs", "client.ts", "fixture-user", "Order"]
                )
            usage = http.get("usage", params={"review": job, "summary": True}).json()
            assert {u["phase"] for u in usage} == {"review", "verify"}
            assert sum(u["input_tokens"] for u in usage) == 144
            assert all(u["estimated_usd"] == pytest.approx(0.000096) for u in usage)
            assert http.get("graph/" + job).json()["edges"]
            assert "manifest" not in result
            diff = http.get("diff/" + job).raise_for_status()
            assert diff.headers["cache-control"] == "no-store"
            row = diff.json()["rows"][0]
            assert "int Id" in row["left"] and "string Id" in row["right"]
            assert row["findings"] == [0] and result["findings"][0]["side"] == "head"
            assert http.get("diff/" + job, params={"file": 1}).status_code == 404
            state["mode"] = "partial"
            assert http.get("reviews/" + job).status_code == 403
            assert http.get("evidence/" + job).status_code == 403
            state["mode"] = "ok"
            evidence = http.get("evidence/" + job).raise_for_status().json()
            assert evidence["candidates"][0]["rule"] == "changed_field_type"
            assert CANARY not in str(evidence) and "client.ts" not in str(evidence)
            asyncio.run(agent_evidence(client_env, job))
            if binary:
                assert cli("me")["sub"] == subject
                assert cli("findings", job)["result"]["findings"] == result["findings"]
                assert any(n["path"] == "buyer/client.ts" for n in cli("impact", job, "Id"))
                assert any(u["review"] == job for u in cli("usage"))
                assert {u["phase"] for u in cli("usage", "--summary")} == {"review", "verify"}
            state["mode"] = "revoked"
            assert http.get("diff/" + job).status_code == 403
            assert http.get("evidence/" + job).status_code == 403
            assert http.get("graph/" + job).status_code == 403
            assert http.get("reviews/" + job).status_code == 403
            asyncio.run(agent_evidence(client_env, job, denied=True))
            if binary:
                cli("findings", job, denied=True)
                cli("impact", job, "Id", denied=True)
            assert len(state["calls"]) == 5

            for mode, allowed_calls in [("lose_after_review", 1), ("lose_after_verify", 2)]:
                state["mode"] = mode
                previous = len(state["calls"])
                denied = submit()
                record = wait(denied)
                assert state["mode"] == "revoked"
                assert record["status"] == "failed" and record["result"] is None
                assert len(state["calls"]) == previous + allowed_calls
                assert http.get("graph/" + denied).status_code == 409
                assert http.get("evidence/" + denied).status_code == 409
                assert len(http.get("usage", params={"review": denied}).json()) == allowed_calls
            state["mode"] = "ok"
            assert wait(submit())["result"]["findings"][0]["rule"] == "changed_field_type"
            from turul.config import Access
            from turul.store import Store

            store = Store(env["TURUL_POSTGRES"], env["TURUL_MONGO"])
            try:
                owner = Access.load(grants).owner(subject)
                snapshot = store.get(owner, job)["lease"]
                match = {"owner": owner, "snapshot": snapshot, "kind": "edges"}
                if restricted:
                    # Append-only runtime: simulate a duplicate rather than a lost edge.
                    duplicate = store.docs.find_one(match, projection={"_id": 0})
                    assert duplicate
                    store.docs.insert_one(duplicate)
                else:
                    assert store.docs.delete_one(match).deleted_count == 1
            finally:
                store.mongo.close()
            for endpoint in ("graph", "search", "impact"):
                assert http.get(f"{endpoint}/{job}", params={"q": "Id"}).status_code == 410
            assert http.get("reviews/" + job).json()["result"]["findings"] == result["findings"]

"""Synthetic issuer, engineering systems and client for the deployment rehearsal."""

import json
import ssl
import sys
import time
from pathlib import Path
from threading import Event

import httpx
import jwt
import trustme
from test_journey import simulated_services


def serve():
    ca = trustme.CA()
    gateway = ca.issue_cert("gateway")
    gateway.private_key_pem.write_to_path("/tls/tls.key")
    gateway.cert_chain_pems[0].write_to_path("/tls/tls.crt")
    ca.cert_pem.write_to_path("/tmp/gateway.pem")
    with simulated_services(
        Path("/trust"), "upstream.test", "0.0.0.0", 9443, "https://upstream.test"
    ) as (issuer, key, _state):
        now = int(time.time())
        for subject in ("reader", "other"):
            claims = {"iss": issuer, "sub": subject, "aud": "turul", "exp": now + 900, "iat": now}
            token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})
            Path("/tmp", subject).write_text(token)
        Path("/tmp/ready").touch()
        Event().wait()


def probe(client, job=None):
    def login(subject):
        client.headers["Authorization"] = "Bearer " + Path("/tmp", subject).read_text()

    for _ in range(30):
        try:
            if client.get("/ready").status_code == 200:
                break
        except httpx.ConnectError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("Gateway did not become ready")
    assert client.get("/v1/me").status_code == 401
    assert client.get("/openapi.json").status_code == 404
    login("reader")
    assert client.get("/v1/me").raise_for_status().json()["sub"] == "reader"
    rejected = client.post("/v1/reviews", content=b"x" * 16385)
    assert rejected.status_code == 413 and rejected.headers["cache-control"] == "no-store"
    if job is None:
        assert client.get("/v1/reviews").json() == []
        response = client.post("/v1/reviews", json={"base": "a" * 40, "head": "b" * 40})
        job = response.raise_for_status().json()["id"]
    for _ in range(120):
        review = client.get("/v1/reviews/" + job).raise_for_status().json()
        if review["status"] in ("failed", "completed"):
            break
        time.sleep(0.5)
    assert review["status"] == "completed"
    assert review["result"]["findings"][0]["rule"] == "changed_field_type"
    assert client.get("/v1/graph/" + job).raise_for_status().json()["edges"]
    diff = client.get("/v1/diff/" + job).raise_for_status()
    assert diff.headers["cache-control"] == "no-store" and diff.json()["rows"][0]["findings"] == [0]
    assert [r["id"] for r in client.get("/v1/reviews").json()] == [job]
    assert sorted(row["phase"] for row in client.get("/v1/usage").json()) == ["review", "verify"]
    login("other")
    assert client.get("/v1/reviews/" + job).status_code == 404
    assert client.get("/v1/graph/" + job).status_code == 404
    assert client.get("/v1/usage").json() == []
    assert any(client.get("/health").status_code == 429 for _ in range(100))
    print(json.dumps({"job": job}))


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    else:
        with httpx.Client(
            base_url="https://gateway:8443",
            verify=ssl.create_default_context(cafile="/tmp/gateway.pem"),
            trust_env=False,
            timeout=30,
        ) as client:
            probe(client, *sys.argv[2:])

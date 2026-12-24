"""Bring up an independent, persistent local Turul demonstration."""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

LAB = Path(__file__).resolve().parent
ROOT = LAB.parent
STATE = LAB / ".turul-state"
PORT = 18080
URL = f"http://127.0.0.1:{PORT}"


def environment():
    return {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(
            (
                "TURUL_",
                "COMPOSE_",
                "GIT_",
                "PG_PASSWORD",
                "MONGO_PASSWORD",
                "APP_PG_PASSWORD",
                "APP_MONGO_PASSWORD",
            )
        )
    }


def initialize():
    subprocess.run([sys.executable, "-I", ROOT / "turul" / "bootstrap.py"], cwd=LAB, check=True)
    repo = STATE / "shop"
    repo.mkdir()
    env = dict(environment(), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args):
        return subprocess.check_output(["git", *args], env=env, cwd=repo, text=True).strip()

    git("init", "-q", "--template=", "-b", "main")
    git("config", "user.name", "Lab")
    git("config", "user.email", "lab@example.invalid")
    for field, price in [("int", 10), ("int", 12), ("string", 12)]:
        (repo / "Order.cs").write_text(
            f"public record Order({field} Id); // private@example.invalid\n\n"
            "class Shop {\n"
            '    void Place(Order order) { bus.Publish("orders", order); }\n'
            f"    int Price() {{ return {price}; }}\n"
            "}\n",
            newline="\n",
        )
        git("add", "Order.cs")
        git("commit", "-qm", f"Order {field}, price {price}")
    provider, model = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    upstream = STATE / "upstream.json"
    upstream.write_text(
        json.dumps({"provider": provider, "model": model, "head": git("rev-parse", "HEAD")})
    )
    upstream.chmod(0o644)
    private = STATE / "grants.json"
    grants = json.loads(private.read_text())
    grants["accounts"]["local"].update(
        profiles=["default", "offline", "challenge", "bad-response", "revoked"],
        providers={
            "shop": "",
            **dict.fromkeys(
                ["buyer", "ticket", "cluster", "requests", "build", "unavailable"], provider
            ),
        },
        models=dict.fromkeys(["reviewer", "verifier", "malformed", "skeptic"], model),
    )
    private.write_text(json.dumps(grants))
    (STATE / "project").write_text("turul-lab-" + secrets.token_hex(6))


def compose(*args):
    project = (STATE / "project").read_text()
    if not re.fullmatch("turul-lab-[a-f0-9]{12}", project):
        raise RuntimeError("Invalid lab project marker")
    env = dict(
        environment(),
        TURUL_CONFIG_DIR=str(LAB / "context"),
        TURUL_GRANTS_FILE=str(STATE / "grants.json"),
        TURUL_GIT_DIR=str(STATE / "shop" / ".git"),
        TURUL_PORT=str(PORT),
    )
    runtime = STATE / "runtime.env"
    if not runtime.exists():
        runtime.touch(mode=0o600, exist_ok=False)
        runtime.write_text(
            f"APP_PG_PASSWORD={secrets.token_hex(32)}\nAPP_MONGO_PASSWORD={secrets.token_hex(32)}\n"
        )
    subprocess.run(
        [
            "docker",
            "compose",
            "--progress",
            "quiet",
            "-p",
            project,
            "--env-file",
            STATE / "compose.env",
            "--env-file",
            runtime,
            "-f",
            ROOT / "compose.yaml",
            "-f",
            ROOT / "compose.storage.yaml",
            "-f",
            LAB / "compose.yaml",
            *args,
        ],
        env=env,
        cwd=ROOT,
        check=True,
    )


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def exercise(full):
    opener = build_opener(ProxyHandler({}), LocalOnly())
    token = (STATE / "token").read_text()

    def call(path, data=None, bearer=token):
        request = Request(
            URL + "/v1/" + path,
            headers={"Authorization": "Bearer " + bearer, "Content-Type": "application/json"},
            data=None if data is None else json.dumps(data).encode(),
        )
        with opener.open(request, timeout=30) as response:
            return json.load(response)

    def run(profile, base="HEAD~1", head="HEAD"):
        job = call("reviews", {"profile": profile, "base": base, "head": head})["id"]
        for _ in range(120):
            review = call("reviews/" + job)
            if review["status"] in {"completed", "failed"}:
                print(profile, review["status"], job, flush=True)
                return review
            time.sleep(0.5)
        raise RuntimeError("Timed out waiting for lab worker")

    for attempt in range(30):
        try:
            call("me")
            break
        except URLError:
            if attempt == 29:
                raise
            time.sleep(1)
    if not full and call("reviews"):
        return
    if full:
        try:
            call("profiles", bearer="invalid")
        except HTTPError as exc:
            assert exc.code == 403
        else:
            raise RuntimeError("Invalid credentials accepted")
        assert {p["name"] for p in call("profiles")} == {
            "default",
            "offline",
            "challenge",
            "bad-response",
            "revoked",
        }
        for profile, calls in [("revoked", 0), ("bad-response", 1)]:
            failed = run(profile)
            assert failed["status"] == "failed" and failed["result"] is None
            assert len(call("usage?review=" + failed["id"])) == calls
        assert not run("challenge")["result"]["findings"]
        offline = run("offline")
        assert offline["result"]["findings"] and not call("usage?review=" + offline["id"])
    clean = run("default", "HEAD~2", "HEAD~1")
    assert not clean["result"]["findings"] and not call("usage?review=" + clean["id"])
    review = run("default")
    result, job = review["result"], review["id"]
    assert result["findings"][0]["rule"] == "changed_field_type"
    assert call("diff/" + job)["rows"][0]["findings"] == [0]
    assert any(e["kind"] == "delivers" for e in call("graph/" + job)["edges"])
    assert any(n["path"] == "buyer/checkout.ts" for n in call(f"impact/{job}?q=Id"))
    assert "private@example.invalid" not in json.dumps(call("evidence/" + job))
    facts = result["live_context"]
    assert facts["build"][0]["log"]["error_lines"] == 1
    assert facts["ticket"][0]["id"] == "SHOP-42" and facts["requests"][0]["value"] == 42
    assert facts["cluster"][0]["selector_matches"][0]["service"] == "orders"
    assert {o["status"] for o in result["observations"]} == {"failed", "under_replicated"}
    charges = call("usage?summary=true&review=" + job)
    assert {u["phase"] for u in charges} == {"review", "verify"}
    assert all(u["estimated_usd"] == 0.000096 for u in charges)


def main():
    if not __debug__:
        raise RuntimeError("The lab requires Python assertions. Run without -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "check", "down"])
    action = parser.parse_args().action
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    if not endpoint.startswith(("npipe://", "unix://")) or os.getenv("DOCKER_HOST"):
        raise RuntimeError("Use a local Docker context with no host override")
    if action == "down":
        if (STATE / "project").exists():
            compose("down")
        return
    if not STATE.exists():
        initialize()
    compose("up", "-d", "--wait", "--build", "--wait-timeout", "150", "--force-recreate")
    exercise(action == "check")
    print(f"Lab ready at {URL}. Use the token in lab\\.turul-state\\token.")


if __name__ == "__main__":
    main()

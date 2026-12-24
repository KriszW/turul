"""Rehearse production startup and recovery in two isolated, disposable installations."""

import json
import os
import secrets
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://upstream.test"


def definitions(directory):
    (directory / "routes.map").write_text("upstream.test simulator:9443;\n")
    context = directory / "context"
    context.mkdir()
    providers = {
        name: {
            "kind": "github",
            "endpoint": ORIGIN,
            "options": {"owner": "app", "repo": name, "paths": [path]},
            "revision": "c" * 40,
        }
        for name, path in (("orders", "order.cs"), ("buyer", "client.ts"))
    }
    profile = {"primary": "orders", "related": ["buyer"], "reviewers": ["test"], "verifier": "test"}
    config = {
        "version": 1,
        "providers": providers,
        "profiles": {"default": profile},
        "models": {"test": {"provider": "anthropic", "model": "test"}},
    }
    (context / "turul.yaml").write_text(json.dumps(config))
    grant = {
        "profiles": ["default"],
        "providers": dict.fromkeys(providers, "fixture-user"),
        "models": {"test": "fixture-model"},
    }
    grants = {
        "issuer": ORIGIN,
        "audience": "turul",
        "jwks": ORIGIN + "/keys",
        "accounts": dict.fromkeys(("reader", "other"), grant),
    }
    (directory / "grants.json").write_text(json.dumps(grants))


@contextmanager
def installation(directory):
    project = "turul-drill-" + secrets.token_hex(8)
    print("Preparing", project, flush=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("TURUL_", "COMPOSE_"))}
    env.update(
        PG_PASSWORD=secrets.token_hex(32),
        MONGO_PASSWORD=secrets.token_hex(32),
        APP_PG_PASSWORD=secrets.token_hex(32),
        APP_MONGO_PASSWORD=secrets.token_hex(32),
        TURUL_CONFIG_DIR=str(directory / "context"),
        TURUL_GRANTS_FILE=str(directory / "grants.json"),
        TURUL_TLS_DIR=str(directory),
        TURUL_ALLOWED_ORIGINS=ORIGIN,
        TURUL_EGRESS_HOST="upstream.test",
        TURUL_EGRESS_MAP=str(directory / "routes.map"),
    )
    command = ["docker", "compose", "--progress", "quiet", "-p", project, "--env-file", os.devnull]
    for name in (
        "compose",
        "compose.storage",
        "compose.production",
        "compose.ingress",
        "compose.egress",
    ):
        command.extend(["-f", ROOT / (name + ".yaml")])
    command.extend(["-f", ROOT / "e2e" / "drill.yaml"])

    def compose(*args, data=None):
        return subprocess.run(
            [*command, *args], cwd=ROOT, env=env, input=data, stdout=subprocess.PIPE, check=True
        ).stdout

    config = json.loads(compose("config", "--format", "json"))
    assert all(network.get("internal") for network in config["networks"].values())
    assert not any(s.get("ports") for s in config["services"].values())
    for name in ("api", "worker"):
        service = config["services"][name]
        assert set(service["networks"]) == (
            {"data", "providers", "ingress"} if name == "api" else {"data", "providers"}
        )
        assert service["read_only"] and all(v["read_only"] for v in service["volumes"])
        assert {v["target"] for v in service["volumes"]} == {
            "/context",
            "/private/grants.json",
            "/trust",
        }
        assert service["environment"]["TURUL_MODE"] == "production"
        assert service["environment"]["TURUL_SCHEMA"] == "preprovisioned"
        assert not any(env[k] in json.dumps(service) for k in ("PG_PASSWORD", "MONGO_PASSWORD"))
    try:
        compose("build", "--quiet", "api", "worker", "migrate", "simulator")
        compose("up", "-d", "--wait", "--wait-timeout", "150", "pg", "docs", "simulator")
        compose("run", "--rm", "--no-deps", "-T", "migrate")
        yield compose
    finally:
        compose("down", "--volumes", "--rmi", "local", "--timeout", "5")


def check(compose, *job):
    compose("up", "-d", "--wait", "--wait-timeout", "150")
    compose("exec", "-T", "api", "python", "-", data=(ROOT / "e2e" / "relay.py").read_bytes())
    report = compose("exec", "-T", "simulator", "python", "/drill.py", "probe", *job)
    return json.loads(report)["job"]


def run():
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    if (
        not __debug__
        or not endpoint.startswith(("unix://", "npipe://"))
        or os.getenv("DOCKER_HOST")
    ):
        raise RuntimeError("Use Python assertions and a local Docker engine without overrides")
    with tempfile.TemporaryDirectory(dir=ROOT / "e2e", prefix=".run-drill-") as name:
        directory = Path(name)
        definitions(directory)
        mongo_auth = (
            ' --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD"'
            " --authenticationDatabase admin"
        )
        with installation(directory) as source:
            job = check(source)
            print("TLS, admission limits, signed review and user separation passed", flush=True)
            source("stop", "gateway", "api", "worker")
            sql = source(
                "exec",
                "-T",
                "pg",
                "pg_dump",
                "-U",
                "turul",
                "--data-only",
                "--no-owner",
                "--no-privileges",
                "-t",
                "public.reviews",
                "-t",
                "public.usage",
                "turul",
            )
            docs = source(
                "exec",
                "-T",
                "docs",
                "sh",
                "-ec",
                "mongodump --archive --db turul --collection artifacts" + mongo_auth,
            )
            with installation(directory) as target:
                target(
                    "exec",
                    "-T",
                    "pg",
                    "psql",
                    "-X",
                    "-U",
                    "turul",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-1",
                    "turul",
                    "-f",
                    "-",
                    data=sql,
                )
                target(
                    "exec",
                    "-T",
                    "docs",
                    "sh",
                    "-ec",
                    "mongorestore --archive --stopOnError --nsInclude=turul.artifacts" + mongo_auth,
                    data=docs,
                )
                assert check(target, job) == job
                print(
                    "Fresh installation: restored review, graph, usage and owner isolation passed"
                )


if __name__ == "__main__":
    run()

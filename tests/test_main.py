"""The server command: what it refuses, and what it tells an operator."""

import json
import os
import socket
from pathlib import Path

import psycopg
import pytest
import yaml

from lab.simulator.oidc import SECRET
from tests.conftest import needs_databases
from tests.world import copy_context
from turul.contracts import BearerCredential, ReviewRequest, Selection
from turul.errors import Denied
from turul.identity import Principal
from turul.main import main
from turul.storage import Database
from turul.vault import Vault, new_key


@pytest.fixture
def server(tmp_path, monkeypatch, capsys):
    """Run a command with a complete development configuration."""
    for name in os.environ:
        if name.startswith("TURUL_") and not name.startswith("TURUL_TEST_"):
            monkeypatch.delenv(name)
    folder = copy_context(tmp_path / "context")
    grants = tmp_path / "grants.yaml"
    grants.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "grants": [
                    {"group": "engineers", "profiles": ["rules-only"], "providers": ["orders"]},
                    {"subject": "alice", "providers": ["shipping", "storefront"]},
                ],
            }
        ),
        "utf-8",
    )
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name in ("primary", "second"):
        (secrets / name).write_text("model-key-value\n", "utf-8")
    sign_ins = tmp_path / "sign-ins"
    sign_ins.mkdir()
    for name in ("campaigns", "gcp"):
        (sign_ins / name).write_text(SECRET + "\n", "utf-8")
    key = tmp_path / "vault.key"
    key.write_text(new_key(), "ascii")
    values = {
        "POSTGRES": "postgresql://u:pg-password@127.0.0.1:1/turul",
        "MONGO": "mongodb://u:mongo-password@127.0.0.1:1/turul",
        "CONTEXT": str(folder),
        "GRANTS": str(grants),
        "SECRETS": str(secrets),
        "SIGN_IN_SECRETS": str(sign_ins),
        "VAULT_KEY_FILE": str(key),
    }
    for name, value in values.items():
        monkeypatch.setenv(f"TURUL_{name}", value)

    def run(*arguments, **changes):
        for name, value in changes.items():
            if value is None:
                monkeypatch.delenv(f"TURUL_{name}")
            else:
                monkeypatch.setenv(f"TURUL_{name}", str(value))
        capsys.readouterr()
        code = main(arguments)
        out, err = capsys.readouterr()
        for secret in ("pg-password", "mongo-password", "model-key-value", SECRET):
            assert secret not in out + err
        return code, out, err

    run.folder = tmp_path
    return run


def test_a_valid_configuration_is_summarized(server):
    code, out, _ = server("check")
    assert code == 0 and "the configuration is valid" in out
    assert "rules-only" in out and "primary" in out
    assert "group 'engineers' needs shipping, storefront from another grant" in out


def test_every_part_of_the_configuration_is_checked(server):
    folder = server.folder

    def fails(expected, **changes):
        code, out, err = server("check", **changes)
        assert code == 1 and expected in err and "valid" not in out, err

    fails("no turul.yaml", CONTEXT=folder)
    fails("TURUL_VAULT_KEY_FILE is not set", CONTEXT=folder / "context", VAULT_KEY_FILE=None)
    (folder / "short.key").write_text("c2hvcnQ=", "ascii")
    fails("32-byte", VAULT_KEY_FILE=folder / "short.key")
    fails("grants cannot be read", VAULT_KEY_FILE=folder / "vault.key", GRANTS=folder / "nope.yaml")
    unknown = {"version": 1, "grants": [{"subject": "alice", "profiles": ["nothing"]}]}
    (folder / "other.yaml").write_text(yaml.safe_dump(unknown), "utf-8")
    fails("'alice' names unknown nothing", GRANTS=folder / "other.yaml")
    (folder / "secrets" / "second").unlink()
    fails("no readable file 'second'", GRANTS=folder / "grants.yaml")
    (folder / "secrets" / "second").write_text("model-key-value", "utf-8")
    (folder / "sign-ins" / "gcp").write_text(f"{SECRET} {SECRET}", "utf-8")
    fails("the client secret for the sign-in of 'gcp' is empty or malformed")
    (folder / "sign-ins" / "gcp").unlink()
    fails("TURUL_SIGN_IN_SECRETS has no readable file 'gcp'")
    fails("the sign-in of 'campaigns' is needed, but", SIGN_IN_SECRETS=None)
    (folder / "sign-ins" / "gcp").write_text(SECRET, "utf-8")
    assert server("check", SIGN_IN_SECRETS=folder / "sign-ins")[0] == 0
    fails("TURUL_LOG_LEVEL", LOG_LEVEL="loud")


def test_the_default_address_of_a_model_needs_permission_too(server):
    folder = server.folder / "context"
    for path in [*folder.glob("providers/*.yaml"), *folder.glob("models/*.yaml")]:
        path.write_text(path.read_text("utf-8").replace("http://", "https://"), "utf-8")
    found = yaml.safe_load((folder / "providers" / "orders.yaml").read_text("utf-8"))
    host = "https://" + found["options"]["endpoint"].split("/")[2]
    production = {
        "MODE": "production",
        "OIDC_ISSUER": "https://login.example",
        "OIDC_AUDIENCE": "turul",
        "ALLOWED_ORIGINS": f"https://login.example,{host}",
    }
    code, _, err = server("check", **production)
    assert code == 1 and "suppliers: https://localhost:9447 is not in TURUL_ALLOWED_ORIGINS" in err
    production["ALLOWED_ORIGINS"] += ",https://localhost:9447"
    assert server("check", **production)[0] == 0
    (folder / "models" / "primary.yaml").write_text("sdk: anthropic\nmodel: claude-x\n", "utf-8")
    code, _, err = server("check")
    assert code == 1 and "https://api.anthropic.com is not in TURUL_ALLOWED_ORIGINS" in err


def test_production_does_not_serve_tokens_unencrypted(server):
    production = {
        "MODE": "production",
        "OIDC_ISSUER": "https://login.example",
        "OIDC_AUDIENCE": "turul",
        "ALLOWED_ORIGINS": "https://login.example",
    }
    code, _, err = server("api", "--host", "0.0.0.0", **production)
    assert code == 1 and "unencrypted" in err
    # Past that guard, the lab's plain HTTP endpoints are what is refused next.
    code, _, err = server("api", "--host", "0.0.0.0", "--port", "0", "--behind-gateway")
    assert code == 1 and "TURUL_ALLOWED_ORIGINS" in err


def test_a_server_that_cannot_start_says_why(server):
    assert "belong together" in server("api", "--cert", "x")[2]
    assert "cannot be used" in server("api", "--cert", "x", "--key", "y")[2]
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        assert f"cannot listen on 127.0.0.1 port {port}" in server("api", "--port", port)[2]
    code, _, err = server("worker", MONGO="https://not-mongo")
    assert code == 1 and "MongoDB address is not valid" in err


def test_unreachable_databases_are_named_without_their_address(server):
    assert "PostgreSQL cannot be reached" in server("migrate")[2]
    assert "TURUL_RUNTIME_PASSWORD is not set" in server("migrate", RUNTIME_ROLE="app")[2]


def test_unexpected_failures_are_logged_by_type_only(server, monkeypatch):
    def broken(*_):
        raise RuntimeError("pg-password")

    monkeypatch.setattr("turul.main.load_context", broken)
    code, out, _ = server("check")
    assert code == 1 and json.loads(out)["kind"] == "RuntimeError"


def test_a_vault_key_can_be_created_and_rotated(server):
    path = server.folder / "new.key"
    assert server("new-key", str(path))[1].strip() == "created"
    before = Vault.from_file(path)
    sealed = before.seal("alice", "orders", BearerCredential(token="t"))
    assert server("new-key", str(path))[1].strip() == "rotated"
    after = Vault.from_file(path)
    assert after.open("alice", "orders", sealed).token.get_secret_value() == "t"
    with pytest.raises(Denied, match="link the account"):
        before.open("alice", "orders", after.seal("alice", "orders", BearerCredential(token="t")))
    assert [item.name for item in server.folder.glob("new.key*")] == ["new.key"]
    assert server("new-key", str(server.folder / "missing" / "x"))[0] == 1


def test_the_api_describes_itself_for_clients(server):
    schema = json.loads(server("openapi")[1])
    assert schema["info"]["title"] == "Turul"
    snapshot = Path(__file__).parent.parent / "clients" / "openapi.json"
    assert schema == json.loads(snapshot.read_text("utf-8")), (
        "the API changed: run 'turul-server openapi' into clients/openapi.json"
    )
    names = [call["operationId"] for path in schema["paths"].values() for call in path.values()]
    assert len(names) == len(set(names))


class TestDatabases:
    pytestmark = needs_databases

    def test_one_command_prepares_both_databases(self, server, empty_postgres, mongo):
        values = {
            "POSTGRES": empty_postgres,
            "MONGO": mongo,
            "RUNTIME_ROLE": "turul_app",
            "RUNTIME_PASSWORD": "app-password",
        }
        for _ in range(2):
            code, out, err = server("migrate", **values)
            assert code == 0, err
            assert "up to date" in out and "app-password" not in out
        parts = psycopg.conninfo.conninfo_to_dict(empty_postgres)
        runtime = psycopg.conninfo.make_conninfo(
            **parts | {"user": "turul_app", "password": "app-password"}
        )
        with psycopg.connect(runtime) as connection:
            assert connection.execute("select count(*) from jobs").fetchone() == (0,)

    def test_a_person_who_left_is_forgotten_and_nobody_else(self, server, empty_postgres, mongo):
        assert server("migrate", POSTGRES=empty_postgres, MONGO=mongo)[0] == 0
        assert "TURUL_OIDC_ISSUER is not set" in server("forget", "alice")[2]
        identity = {"issuer": "https://login.example", "audience": "turul", "method": "oidc"}
        owners = {name: Principal(subject=name, **identity).owner for name in ("alice", "bob")}
        database = Database(empty_postgres).open()
        try:
            for owner in owners.values():
                database.put_account(owner, "orders", b"sealed", None, False)
                request = ReviewRequest(profile="backend", selection=Selection(change=1))
                review = database.submit(owner, {}, request, "", "revision")
                database.start_call(review, owner, review, "review", "anthropic", "model")
            sign_in = {"OIDC_ISSUER": identity["issuer"], "OIDC_AUDIENCE": "turul"}
            code, out, err = server("forget", "alice", **sign_in)
            assert code == 0 and "removed 1 linked accounts and 1 questions and reviews" in out, err
            assert not database.accounts(owners["alice"])
            assert not database.list(owners["alice"], 10)
            assert len(database.usage(owners["alice"], None, 10)) == 1
            assert database.accounts(owners["bob"]) and database.list(owners["bob"], 10)
            again = server("forget", "alice")[1]
            assert "removed 0 linked accounts and 0 questions and reviews" in again
        finally:
            database.close()

    def test_an_unprepared_database_is_not_used(self, server, empty_postgres, mongo):
        code, _, err = server("worker", POSTGRES=empty_postgres, MONGO=mongo)
        assert code == 1 and "PostgreSQL" in err


def test_links_out_of_the_context_are_refused(server):
    context = server.folder / "context"
    inside, outside = context / "..data", server.folder / "elsewhere"
    try:
        inside.mkdir()
        (inside / "turul.yaml").write_text((context / "turul.yaml").read_text("utf-8"), "utf-8")
        (context / "turul.yaml").unlink()
        (context / "turul.yaml").symlink_to(inside / "turul.yaml")
    except OSError:
        pytest.skip("this account may not create symbolic links")
    assert server("check")[0] == 0
    outside.mkdir()
    (inside / "turul.yaml").rename(outside / "turul.yaml")
    (context / "turul.yaml").unlink()
    (context / "turul.yaml").symlink_to(outside / "turul.yaml")
    assert "links to another directory" in server("check")[2]

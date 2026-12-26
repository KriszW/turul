"""The API as clients use it: real databases, signed access tokens, simulated providers."""

from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from lab.simulator.oidc import access_token
from tests.conftest import BASE, needs_databases
from tests.models import settings
from tests.world import Lab
from turul.api import Services, create_app
from turul.ask.agents import Agents
from turul.ask.desks import Desks
from turul.identity import Authenticator, Oidc
from turul.storage import Files

pytestmark = needs_databases
OWN = "sim-alice-anthropic-token"


class Api:
    """The server, its worker and people who call it."""

    def __init__(self, sim, folder, database, artifacts):
        self.lab = Lab(sim, folder, database, artifacts)
        self.world, self.sim = self.lab.world, sim
        self.world.grant("alice", "bob")
        self.settings = settings(
            oidc_issuer=f"{BASE}/oidc", oidc_audience="turul", oidc_client_id="turul-lab"
        )
        self.services = None
        self.client = self.serve()

    def serve(self):
        """Start the server again, for example with a changed context."""
        world = self.world
        oidc = Oidc(self.settings, True, self.sim.client())
        gate = world.new_gate()
        if self.services:
            self.services.desks.close()
        desks = Desks(gate, world.context, Files(self.lab.database), clock=lambda: world.time)
        self.services = Services(
            settings=self.settings,
            context=world.context,
            database=self.lab.database,
            store=self.lab.artifacts,
            grants=world.grants,
            accounts=world.accounts,
            gate=gate,
            desks=desks,
            agents=Agents(
                desks, world.context.names, world.context.providers, clock=lambda: world.time
            ),
            authenticate=Authenticator(self.settings, world.grants, oidc),
        )
        self.client = TestClient(create_app(self.services), raise_server_exceptions=False)
        return self.client

    def call(self, method, path, person="alice", token=None, **values):
        token = token or access_token(self.sim, person)
        headers = {"Authorization": f"Bearer {token}"} | values.pop("headers", {})
        return self.client.request(method, path, headers=headers, **values)

    def get(self, url, person="alice", /, **query):
        return self.call("GET", url, person, params=query)

    def submit_question(self, question, profile="company", person="alice", key=None, **values):
        body = {"profile": profile, "question": question, **values}
        headers = {"Idempotency-Key": key} if key else {}
        return self.call("POST", "/v1/questions", person, json=body, headers=headers)

    def ask(self, question, *arguments, person="alice", **values):
        """Ask a question, let the worker answer it and return its path."""
        answer = self.submit_question(question, *arguments, person=person, **values)
        assert answer.status_code == 202, answer.text
        assert self.lab.worker.run_once()
        return f"/v1/questions/{answer.json()['id']}"

    def look(self, tool, profile="company", person="alice", **lookup):
        body = {"profile": profile, "lookup": {"tool": tool, **lookup}}
        return self.call("POST", "/v1/lookups", person, json=body)


@pytest.fixture
def api(sim, tmp_path, database, artifacts):
    api = Api(sim, tmp_path, database, artifacts)
    yield api
    api.services.desks.close()


def refused(answer, status, code):
    assert answer.status_code == status, answer.text
    body = answer.json()
    assert body["error"]["code"] == code, body
    return body["error"]["message"]


# --- the service ----------------------------------------------------------------------


def test_readiness_needs_a_worker_with_the_same_context(api):
    assert api.client.get("/health").json() == {"status": "ok", "checks": {}}
    answer = api.client.get("/ready")
    checks = {"postgres": True, "mongo": True, "grants": True, "worker": False}
    assert (answer.status_code, answer.json()["checks"]) == (503, checks)
    api.lab.database.heartbeat("other", "another-revision")
    assert api.client.get("/ready").status_code == 503
    api.lab.database.heartbeat("worker", api.world.context.revision)
    answer = api.client.get("/ready")
    assert (answer.status_code, answer.json()["status"]) == (200, "ok")
    api.world.grants_file.unlink()
    answer = api.client.get("/ready")
    assert (answer.status_code, answer.json()["checks"]["grants"]) == (503, False)


def test_clients_learn_how_to_sign_in(api):
    assert api.client.get("/v1/auth").json() == {
        "method": "oidc",
        "issuer": f"{BASE}/oidc",
        "client_id": "turul-lab",
        "scope": "openid profile offline_access",
    }


def test_nothing_else_answers_without_a_person(api):
    job = str(uuid4())
    values = {"question": job, "name": "orders", "evidence": "e1", "step": "1"}
    routes = [
        (method, path.format_map(values))
        for path, methods in create_app().openapi()["paths"].items()
        for method in methods
        if path not in ("/health", "/ready", "/v1/auth")
    ]
    assert len(routes) == 20
    for method, path in [*routes, ("get", "/openapi.json"), ("get", "/docs"), ("get", "/nope")]:
        answer = api.client.request(method, path)
        refused(answer, 401, "unauthenticated")
        assert answer.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "claims",
    [{"exp": 1}, {"aud": "another-app"}, {"iss": "https://elsewhere.test"}, {"sub": None}],
    ids=["expired", "audience", "issuer", "subject"],
)
def test_tokens_that_were_not_meant_for_this_server_are_refused(api, claims):
    token = access_token(api.sim, "alice", **claims)
    refused(api.call("GET", "/v1/me", token=token), 401, "unauthenticated")


def test_an_identity_provider_that_is_down_is_reported_as_such(api):
    api.sim.failures.append({"path": "/oidc", "status": 503})
    refused(api.get("/v1/me"), 503, "unavailable")


def test_a_lost_database_is_reported_without_details(api):
    api.lab.database.close()
    message = refused(api.get("/v1/questions"), 503, "unavailable")
    assert message == "PostgreSQL is not ready"


# --- people, profiles and accounts --------------------------------------------------------


def test_people_see_only_what_they_were_granted(api):
    me = api.get("/v1/me").json()
    assert me["subject"] == "alice" and len(me["profiles"]) == 5
    api.world.grant("alice", profiles=["rules-only", "backend"], without=("metrics",))
    assert api.get("/v1/me").json()["profiles"] == ["rules-only"]
    assert [item["name"] for item in api.get("/v1/profiles").json()] == ["rules-only"]
    names = {item["name"] for item in api.get("/v1/accounts").json()}
    assert names == {"orders", "shipping", "storefront"}
    eve = api.get("/v1/me", "eve").json()
    assert eve["profiles"] == [] and api.get("/v1/accounts", "eve").json() == []


def test_profiles_name_the_accounts_that_are_still_missing(api):
    found = {item["name"]: item for item in api.get("/v1/profiles").json()}
    assert found["backend"]["missing_accounts"] == []
    primary = {"name": "primary", "sdk": "anthropic", "model": "claude-sonnet-5"}
    assert found["backend"]["model"] == primary
    assert found["frontend"]["providers"] == ["storefront", "orders", "tickets", "pipelines"]
    assert found["operations"]["missing_accounts"] == ["personal"]
    assert found["operations"]["model"]["name"] == "personal"
    assert found["rules-only"]["model"] is None
    assert "Why may only staff cancel an order?" in found["company"]["examples"]
    assert found["rules-only"]["examples"] == []
    bob = {item["name"]: item for item in api.get("/v1/profiles", "bob").json()}
    assert bob["rules-only"]["missing_accounts"] == ["orders", "shipping", "storefront"]


def test_an_account_can_be_linked_checked_and_unlinked(api):
    path = "/v1/accounts/orders"
    refused(api.call("POST", f"{path}/check", "bob"), 403, "account_not_linked")
    token = "sim-bob-github-token"
    answer = api.call("PUT", path, "bob", json={"kind": "bearer", "token": token})
    assert (answer.status_code, answer.content) == (204, b"")
    assert api.call("POST", f"{path}/check", "bob").status_code == 204
    listed = api.get("/v1/accounts", "bob")
    orders = next(item for item in listed.json() if item["name"] == "orders")
    assert orders["linked"] and orders["accepts"] == ["bearer"]
    assert orders["sign_in"]["device_url"].endswith("/accounts/github/device")
    assert orders["sign_in"]["client_secret"] is None
    assert token not in listed.text
    assert api.call("DELETE", path, "bob").status_code == 204
    refused(api.call("DELETE", path, "bob"), 404, "not_found")
    # Alice's own account of the same name was never involved.
    assert api.call("POST", f"{path}/check").status_code == 204


def test_checking_an_account_asks_the_provider_every_time(api):
    path = "/v1/accounts/orders/check"
    assert api.call("POST", path).status_code == 204
    api.sim.denied.add(("alice", "orders"))
    refused(api.call("POST", path), 403, "upstream_denied")
    api.sim.denied.clear()
    api.sim.failures.append({"path": "/github", "status": 500})
    refused(api.call("POST", path), 503, "unavailable")


def test_checking_a_model_account_never_calls_the_model(api):
    path = "/v1/accounts/personal"
    refused(api.call("POST", f"{path}/check"), 403, "account_not_linked")
    api.call("PUT", path, json={"kind": "bearer", "token": OWN})
    assert api.call("POST", f"{path}/check").status_code == 204
    assert not api.lab.model_requests()


@pytest.mark.parametrize("name", ["nothing", "primary", "metrics"])
def test_only_accounts_a_person_needs_can_be_linked(api, name):
    """An unknown name, a model paid for by the operator and one that is not granted."""
    api.world.grant("alice", profiles=["rules-only", "frontend"], without=("metrics",))
    answer = api.call("PUT", f"/v1/accounts/{name}", json={"kind": "bearer", "token": "t"})
    assert refused(answer, 404, "not_found") == "no such account"
    refused(api.call("POST", f"/v1/accounts/{name}/check"), 404, "not_found")


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "basic", "username": "alice", "password": "hunter2-secret"},
        {"kind": "bearer", "token": "hunter2-secret", "expires_at": "2020-01-01T00:00:00Z"},
        {"kind": "hunter2-secret"},
        {"kind": "bearer", "token": ["hunter2-secret"]},
        {"kind": "bearer", "token": "x", "hunter2-secret": 1},
    ],
    ids=["kind", "expired", "unknown", "type", "extra"],
)
def test_refused_credentials_are_never_repeated(api, body):
    answer = api.call("PUT", "/v1/accounts/orders", json=body)
    refused(answer, 422, "invalid")
    assert "hunter2" not in answer.text

"""The API as clients use it: real databases, signed access tokens, simulated providers."""

import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from lab.simulator.oidc import access_token
from lab.simulator.systems import CANARIES
from tests.conftest import BASE, needs_databases
from tests.models import settings
from tests.world import Lab
from turul.api import Services, create_app
from turul.ask.agents import Agents
from turul.ask.desks import Desks
from turul.contracts import BearerCredential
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

    def submit(self, profile="backend", change=101, person="alice", key=None, **values):
        body = {"profile": profile, "selection": {"change": change}, **values}
        headers = {"Idempotency-Key": key} if key else {}
        return self.call("POST", "/v1/reviews", person, json=body, headers=headers)

    def review(self, *arguments, **values):
        """Submit a review, let the worker carry it out and return its path."""
        answer = self.submit(*arguments, **values)
        assert answer.status_code == 202, answer.text
        assert self.lab.worker.run_once()
        path = f"/v1/reviews/{answer.json()['id']}"
        found = self.get(path)
        assert found.json()["state"] == "completed", found.text
        return path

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
    values = {"review": job, "question": job, "name": "orders", "evidence": "e1", "step": "1"}
    routes = [
        (method, path.format_map(values))
        for path, methods in create_app().openapi()["paths"].items()
        for method in methods
        if path not in ("/health", "/ready", "/v1/auth")
    ]
    assert len(routes) == 28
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
    message = refused(api.get("/v1/reviews"), 503, "unavailable")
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
    assert found["backend"]["reviewers"] == [
        {"name": "primary", "sdk": "anthropic", "model": "claude-sonnet-5"}
    ]
    assert found["backend"]["model"]["name"] == "primary"
    assert found["operations"]["missing_accounts"] == ["personal"]
    assert found["operations"]["model"]["name"] == "personal"
    assert found["rules-only"]["model"] is None
    assert found["rules-only"]["verifier"] is None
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


# --- submitting ---------------------------------------------------------------------------


def test_a_review_from_submission_to_result(api):
    answer = api.submit(tickets=["SHOP-12"])
    assert answer.status_code == 202
    queued = answer.json()
    assert (queued["state"], queued["result"], queued["title"]) == ("queued", None, "")
    path = f"/v1/reviews/{queued['id']}"
    assert api.get(path).json()["state"] == "queued"
    refused(api.get(f"{path}/diff"), 409, "no_result")
    refused(api.get(f"{path}/context"), 409, "no_result")
    refused(api.get(f"{path}/evidence"), 409, "no_result")
    assert api.lab.worker.run_once()
    done = api.get(path).json()
    assert (done["state"], done["findings"], done["withheld"]) == ("completed", 2, False)
    assert {f["rule"] for f in done["result"]["findings"]} == {"message_field_missing"}


def test_repeating_a_submission_does_not_start_a_second_review(api):
    first = api.submit(key="submission-1")
    again = api.submit(key="submission-1")
    assert first.json()["id"] == again.json()["id"]
    refused(api.submit(change=102, key="submission-1"), 409, "conflict")
    assert len(api.get("/v1/reviews").json()["reviews"]) == 1
    refused(api.submit(key="short"), 422, "invalid")


def test_a_person_without_a_grant_cannot_tell_which_profiles_exist(api):
    unknown = refused(api.submit("nothing"), 403, "profile_denied")
    assert refused(api.submit("backend", person="eve"), 403, "profile_denied") == unknown
    api.world.grant("alice", without=("metrics",))
    refused(api.submit("backend"), 403, "provider_denied")


def test_missing_accounts_are_named_before_anything_is_queued(api):
    message = refused(api.submit("operations"), 403, "account_not_linked")
    assert message == "link an account for personal first"
    api.world.accounts.link(
        api.lab.alice,
        api.world.context,
        "orders",
        BearerCredential(token="t", expires_at=datetime.now(UTC) + timedelta(seconds=0.2)),
    )
    time.sleep(0.3)
    assert "orders" in refused(api.submit("rules-only"), 403, "account_not_linked")
    assert api.get("/v1/reviews").json()["reviews"] == []


def test_invalid_requests_say_where_and_not_what(api):
    secret = "hunter2-secret"
    for values in (
        {"related": {"search": {"change": 1}}, "profile": "rules-only"},
        {"selection": {"change": secret}},
        {"selection": {}},
        {"tickets": [secret * 50]},
        {"pending": [{"path": "../" + secret, "text": secret}]},
        {secret: 1},
        {"related": {secret.upper() + " ": {"change": 1}}},
    ):
        body = {"profile": "backend", "selection": {"change": 101}} | values
        answer = api.call("POST", "/v1/reviews", json=body)
        refused(answer, 422, "invalid")
        assert secret not in answer.text
    for raw in (b"", b"{", b"[]", b'"x"', b"\xff\xfe"):
        refused(api.call("POST", "/v1/reviews", content=raw), 422, "invalid")
    assert api.get("/v1/reviews").json()["reviews"] == []


def test_uncommitted_files_are_reviewed_and_shown(api):
    path = "src/OrdersController.cs"
    text = api.sim.shop["orders"]
    current = text.commits[text.branches["main"]][path].decode()
    assert "[Authorize" in current
    edited = "\n".join(line for line in current.split("\n") if "[Authorize" not in line)
    review = api.review(
        "rules-only",
        selection={"base": "main", "head": "main"},
        pending=[{"path": path, "text": edited}, {"path": "notes.txt", "text": "new\n"}],
    )
    assert "authorization_removed" in {
        f["rule"] for f in api.get(review).json()["result"]["findings"]
    }
    diff = api.get(f"{review}/diff").json()
    assert diff["files"][diff["selected"]]["path"] == path
    assert any(r["kind"] == "removed" and "[Authorize" in r["base_text"] for r in diff["rows"])
    added = api.get(f"{review}/diff", path="notes.txt").json()
    assert [(r["kind"], r["head_text"]) for r in added["rows"]] == [("added", "new")]


# --- reading ------------------------------------------------------------------------------

DETAIL = ("", "/context", "/diff", "/graph", "/evidence")


def test_a_review_exists_only_for_its_owner(api):
    path = api.review()
    api.world.link("bob")
    for part in DETAIL:
        refused(api.get(path + part, "bob"), 404, "not_found")
        refused(api.get(f"/v1/reviews/{uuid4()}{part}"), 404, "not_found")
    refused(api.call("POST", f"{path}/cancel", "bob"), 404, "not_found")
    assert api.get("/v1/reviews", "bob").json() == {"reviews": [], "next": None}
    assert api.get("/v1/usage", "bob").json() == {"calls": [], "totals": []}
    assert api.get("/v1/usage", "bob", review=path.rsplit("/", 1)[1]).json()["calls"] == []


@pytest.mark.parametrize("how", ["profile", "provider", "host", "account", "binding", "down"])
def test_losing_access_to_one_source_closes_the_whole_review(api, how):
    path = api.review()
    assert api.get(path).status_code == 200
    if how == "profile":
        api.world.grant("alice", profiles=["rules-only"])
        expected = (403, "profile_denied")
    elif how == "provider":
        api.world.grant("alice", without=("notifications",))
        expected = (403, "provider_denied")
    elif how == "host":
        api.sim.denied.add(("alice", "shipping"))
        api.world.time += 61
        expected = (403, "upstream_denied")
    elif how == "account":
        assert api.call("DELETE", "/v1/accounts/shipping").status_code == 204
        expected = (403, "account_not_linked")
    elif how == "binding":
        api.world.edit("providers/ledger.yaml", "shop/ledger", "shop/other")
        api.serve()
        expected = (403, "context_changed")
    else:
        api.sim.failures.append({"path": "/github/repos/shop/orders", "status": 500})
        api.world.time += 61
        expected = (503, "unavailable")
    for part in DETAIL:
        refused(api.get(path + part), *expected)
    row = api.get("/v1/reviews").json()["reviews"][0]
    assert row["withheld"] and row["title"] == "" and row["findings"] is None
    assert (row["profile"], row["state"]) == ("backend", "completed")


def test_history_is_paged_without_gaps_or_repeats(api):
    ids = [api.submit("rules-only").json()["id"] for _ in range(5)]
    seen, before = [], None
    while True:
        page = api.get("/v1/reviews", limit=2, **({"before": before} if before else {})).json()
        seen += [row["id"] for row in page["reviews"]]
        before = page["next"]
        if not before:
            break
    assert seen == ids[::-1]


@pytest.mark.parametrize("query", [{"before": "nonsense"}, {"before": "é"}, {"limit": 0}])
def test_pages_that_do_not_exist_are_refused(api, query):
    refused(api.get("/v1/reviews", **query), 422, "invalid")


def test_a_review_that_expires_while_it_is_listed_disappears(api, monkeypatch):
    api.review()
    monkeypatch.setattr(api.lab.database, "contributors", lambda owner, reviews: {})
    assert api.get("/v1/reviews").json()["reviews"] == []
    path = f"/v1/reviews/{api.submit('rules-only').json()['id']}"
    refused(api.get(path), 404, "not_found")


def test_a_review_can_be_cancelled_even_after_access_was_lost(api):
    path = f"/v1/reviews/{api.submit().json()['id']}"
    api.world.grant("bob")
    assert api.call("POST", f"{path}/cancel").status_code == 204
    refused(api.call("POST", f"{path}/cancel"), 409, "conflict")
    api.world.grant("alice")
    assert api.get(path).json()["state"] == "cancelled"
    assert not api.lab.worker.run_once()


# --- detail -------------------------------------------------------------------------------


def test_context_is_read_live_and_logs_are_tokenized(api):
    path = api.review(change=102, tickets=["SHOP-12"])
    answer = api.get(f"{path}/context")
    report = answer.json()
    assert report["gaps"] == []
    ticket = next(fact for fact in report["facts"] if fact["provider"] == "tickets")
    assert ticket["title"] == "Protect order cancellation" and not ticket["sensitive"]
    sensitive = [fact for fact in report["facts"] if fact["sensitive"]]
    assert {fact["provider"] for fact in sensitive} >= {"builds", "metrics"}
    assert sum(fact["redacted"] for fact in sensitive) >= 4
    for canary in CANARIES.values():
        assert canary not in json.dumps(sensitive)
    api.sim.failures.append({"path": "/jira", "status": 500})
    later = api.get(f"{path}/context").json()
    assert any("tickets" in gap for gap in later["gaps"])
    assert "tickets" not in {fact["provider"] for fact in later["facts"]}


def test_context_needs_the_grants_of_the_profile_as_it_is_now(api):
    path = api.review("rules-only")
    assert api.get(f"{path}/context").json() == {"facts": [], "gaps": []}
    file = "profiles/rules-only.yaml"
    api.world.edit(file, "source: orders", "source: orders\ncontext: [metrics]")
    api.world.grant("alice", without=("metrics",))
    api.serve()
    assert api.get(path).status_code == 200
    refused(api.get(f"{path}/context"), 403, "provider_denied")


def test_the_diff_opens_at_a_finding_and_marks_its_lines(api):
    path = api.review()
    diff = api.get(f"{path}/diff").json()
    assert (diff["source"], diff["selected"], diff["note"]) == ("orders", 0, None)
    assert [(f["path"], f["status"], f["findings"]) for f in diff["files"]] == [
        ("src/Contracts/OrderPlaced.cs", "modified", 2),
        ("src/OrderService.cs", "unchanged", 2),
    ]
    marked = [row for row in diff["rows"] if row["findings"]]
    findings = {f["fingerprint"] for f in api.get(path).json()["result"]["findings"]}
    assert marked and {name for row in marked for name in row["findings"]} >= findings
    assert any(row["kind"] == "changed" for row in diff["rows"])


def test_unchanged_code_behind_a_finding_can_be_opened(api):
    path = api.review()
    diff = api.get(f"{path}/diff", source="shipping").json()
    file = diff["files"][diff["selected"]]
    assert file["status"] == "unchanged" and file["findings"]
    assert {row["kind"] for row in diff["rows"]} <= {"same", "gap"}
    assert any(row["findings"] for row in diff["rows"]) and diff["note"] is None


def test_a_diff_shows_only_what_belongs_to_the_review(api):
    path = api.review("rules-only", 102)
    for query in (
        {"path": "src/PlaceOrder.cs"},
        {"path": "../secrets"},
        {"source": "search"},
        {"source": "shipping", "path": "nothing"},
    ):
        refused(api.get(f"{path}/diff", **query), 404, "not_found")
    refused(api.get(f"{path}/diff", source="Not A Slug"), 422, "invalid")
    empty = api.get(f"{path}/diff", source="shipping").json()
    assert (empty["files"], empty["selected"], empty["rows"]) == ([], None, [])


def test_files_that_cannot_be_shown_say_why(api):
    from turul.review.collect import MAX_FILE

    main = api.sim.shop["orders"]
    before = main.commits[main.branches["main"]]["src/PlaceOrder.cs"]
    api.world.commit(
        "orders",
        {
            "logo.png": b"\x89PNG\0\0",
            "huge.txt": b"x" * (MAX_FILE + 1),
            "src/PlaceOrder.cs": before.replace(b"\n", b"\r\n"),
        },
        103,
    )
    path = api.review("rules-only", 103)

    def note(name):
        diff = api.get(f"{path}/diff", path=name).json()
        return diff["note"], [row for row in diff["rows"] if row["kind"] != "gap"]

    assert note("logo.png") == ("This is not a text file.", [])
    assert note("huge.txt") == ("This file is too large to show here.", [])
    assert note("src/PlaceOrder.cs")[0].startswith("Only line endings")


def test_the_graph_can_be_followed_from_any_node(api):
    path = api.review()
    whole = api.get(f"{path}/graph").json()
    known = {node["id"]: node for node in whole["nodes"]}
    assert not whole["truncated"] and datetime.fromisoformat(whole["expires_at"])
    topic = next(node for node in whole["nodes"] if node["kind"] == "topic")
    near = api.get(f"{path}/graph", focus=topic["id"], depth=1).json()
    assert topic["id"] == near["nodes"][0]["id"] and 1 < len(near["nodes"]) < len(known)
    assert {node["source"] for node in near["nodes"]} >= {"orders", "shipping"}
    further = api.get(f"{path}/graph", focus=topic["id"], depth=3).json()
    assert len(further["nodes"]) > len(near["nodes"])
    refused(api.get(f"{path}/graph", focus="nothing"), 404, "not_found")
    refused(api.get(f"{path}/graph", depth=99), 422, "invalid")


def test_agents_get_findings_without_anything_that_identifies_them(api):
    path = api.review(tickets=["SHOP-12"])
    answer = api.get(f"{path}/evidence")
    body = answer.json()
    assert body["notice"] == "names_paths_and_source_withheld"
    assert [f["rule"] for f in body["findings"]] == ["message_field_missing"] * 2
    cited = {name for finding in body["findings"] for name in finding["facts"]}
    assert cited <= {fact["id"] for fact in body["facts"]}
    private = ("BuyerId", "OrderPlaced", "orders", "shipping", "SHOP", ".cs", "alice")
    for text in (*private, *CANARIES.values()):
        assert text not in answer.text


def test_details_that_have_expired_are_reported_and_the_result_stays(api):
    path = api.review()
    api.lab.artifacts._db["manifests"].delete_many({})
    for part in ("/diff", "/graph", "/evidence"):
        refused(api.get(path + part), 410, "expired")
    assert api.get(path).json()["findings"] == 2


def test_usage_is_reported_per_review_and_in_total(api):
    first, second = api.review(), api.review(change=102)
    whole = api.get("/v1/usage").json()
    one = api.get("/v1/usage", review=first.rsplit("/", 1)[1]).json()
    other = api.get("/v1/usage", review=second.rsplit("/", 1)[1]).json()
    assert len(whole["calls"]) == len(one["calls"]) + len(other["calls"])
    assert len(one["calls"]) and {c["status"] for c in whole["calls"]} == {"completed"}
    assert whole["totals"] and whole["totals"][0]["input_tokens"]
    assert len(api.get("/v1/usage", limit=1).json()["calls"]) == 1
    refused(api.get("/v1/usage", review="nothing"), 422, "invalid")

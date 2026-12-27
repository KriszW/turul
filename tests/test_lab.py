"""User journeys through real processes: TLS, sign-in, API, worker, databases, systems.

These start the lab on ports of their own. Everything they do goes through the same
doors a person or an operator would use.
"""

import json
import os
import re
import subprocess
import sys
import time

import httpx
import pytest

from lab.environment import ROOT, Environment, docker
from lab.people import Person
from lab.simulator.systems import CANARIES

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not os.environ.get("TURUL_TEST_LAB"),
        reason="set TURUL_TEST_LAB=1 to start whole processes and databases",
    ),
]
PORT = 19443
WHY = "Why may only staff cancel an order?"
STAFF = "Only an authenticated member of staff may cancel an order."
DEADLINE = "What is the refund deadline?"
MORE = "Why do we give them more than the law asks for?"


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    environment = Environment(tmp_path_factory.mktemp("lab") / "state", PORT)
    # Short enough to see a crashed worker's question being given up.
    environment.changes = {"TURUL_LEASE_SECONDS": "6"}
    with environment:
        yield environment


@pytest.fixture(autouse=True)
def calm(lab):
    yield
    lab.control("recover")
    lab.control("model", mode="careful")
    lab.control("live", token_lifetime=3600)
    lab.grant("engineers")
    for name in ("api", "worker"):
        if name not in lab.running:
            lab.start(name)
    lab.ready()


@pytest.fixture
def person(lab):
    people = []

    def find(name="alice", link=True):
        found = Person(name, lab.api, lab.verify).sign_in()
        people.append(found)
        if link:
            found.link()
        return found

    yield find
    for found in people:
        found.close()


def error(response):
    return response.status_code, response.json()["error"]["code"]


def until(check, seconds=30):
    deadline = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.1)
    return found


def said(question):
    return [statement["text"] for statement in question["answer"]["statements"]]


def rules(found):
    """What the comparison of a change says that it breaks."""
    return {item["details"]["rule"] for item in found["items"] if item["kind"] == "impact"}


def started(alice, question):
    """Whether a model has been asked by now."""
    return lambda: alice.get("/v1/usage", question=question)["calls"]


# --- questions --------------------------------------------------------------------------


def test_from_signing_in_to_everything_behind_an_answer(lab, person):
    alice = person(link=False)
    assert alice.get("/v1/me")["subject"] == "alice"
    company = next(p for p in alice.get("/v1/profiles") if p["name"] == "company")
    assert set(company["missing_accounts"]) == set(alice.link()) - {"personal"}
    assert alice.ask("POST", "/v1/accounts/orders/check").status_code == 204
    names = {source["name"] for source in alice.get("/v1/profiles/company/sources")["sources"]}
    assert {"orders", "tickets", "mail", "logs", "metrics"} <= names

    done = alice.question(WHY)
    assert (done["state"], done["failure"]) == ("completed", None)
    assert said(done)[0] == STAFF and done["answer"]["gaps"] == []
    path = f"/v1/questions/{done['id']}"
    cited = {item["source"]: item for item in done["answer"]["citations"]}
    assert {"orders", "tickets"} <= cited.keys()
    [ticket] = alice.get(f"{path}/evidence/{cited['tickets']['id']}")["items"]
    assert ticket["place"] == "SHOP-12" and "Ilona Varga" in ticket["text"]

    # The model was told the same thing without the name, and people can check that.
    shown = alice.get(f"{path}/shown")["shown"]
    [told] = [item for item in shown if item["id"] == cited["tickets"]["id"]]
    assert "<person:" in told["text"] and "Varga" not in json.dumps(shown)
    sent = [alice.get(f"{path}/sent/{n}") for n in range(1, done["answer"]["steps"] + 1)]
    received = [json.loads(r["body"]) for r in lab.control("requests") if "/anthropic/" in r["url"]]
    texts = [body["messages"][0]["content"] for body in received]
    assert [step["text"] for step in sent] == texts[-len(sent) :]
    # Only what is in the answer is explained, and nobody is named in this one.
    assert alice.get(f"{path}/names") == {"names": {}, "gaps": []}
    calls = alice.get("/v1/usage", question=done["id"])["calls"]
    assert len(calls) == len(sent) and {call["status"] for call in calls} == {"completed"}


def test_a_conversation_knows_what_was_meant(person):
    alice = person()
    first = alice.question(DEADLINE)
    done = alice.question(MORE, follows=first["id"])
    assert said(done) == ["Because parcels to the islands often come late."]
    assert done["conversation"] == first["id"]
    page = alice.get("/v1/questions", conversation=first["id"])
    assert [item["title"] for item in page["questions"]] == [MORE, DEADLINE]


def test_two_people_get_different_answers_to_the_same_question(person):
    alice, bob = person(), person("bob")
    first, second = alice.submit_question(DEADLINE), bob.submit_question(DEADLINE)
    mine = alice.wait(first)
    theirs = bob.wait(second)
    assert "30 days" in said(mine)[0]
    assert "not decided yet" in said(theirs)[0] and "30 days" not in json.dumps(theirs)
    assert error(bob.ask("GET", f"/v1/questions/{first}")) == (404, "not_found")
    hidden = bob.look("open", reference="src/api.ts", sources=["storefront"])
    assert hidden["items"] == [] and hidden["gaps"]


def test_logs_are_looked_up_without_a_model(lab, person):
    alice = person()
    before = len([r for r in lab.control("requests") if "/anthropic/" in r["url"]])
    chosen = {"field": "Caller", "op": "is", "value": CANARIES["email"]}
    found = alice.look("rows", table="requests", sources=["logs"], filters=[chosen])
    # People see what they may see anyway. Only a model gets it without the names.
    assert found["gaps"] == [] and CANARIES["email"] in json.dumps(found["items"][0]["rows"])
    assert len([r for r in lab.control("requests") if "/anthropic/" in r["url"]]) == before


def test_losing_a_grant_closes_old_answers_at_once(lab, person):
    alice = person()
    done = alice.question(WHY)
    path = f"/v1/questions/{done['id']}"
    lab.grant("somebody-else")
    for part in ("", "/shown", "/sent/1", "/names", "/evidence/e1"):
        assert error(alice.ask("GET", path + part))[0] == 403, part
    [row] = [q for q in alice.get("/v1/questions")["questions"] if q["id"] == done["id"]]
    assert row["withheld"] and row["title"] == "" and row["statements"] is None
    lab.grant("engineers")
    assert said(alice.get(path)) == said(done)


def test_a_system_that_is_down_is_a_gap_in_the_answer(lab, person):
    alice = person()
    lab.control("fail", path="^/jira", status=500)
    done = alice.question(WHY)
    assert done["state"] == "completed" and STAFF in said(done)
    assert any("tickets" in gap for gap in done["answer"]["gaps"])


@pytest.mark.parametrize(
    ("mode", "why"),
    [("malformed", "did not follow"), ("refuse", "declined"), ("cut-off", "cut off")],
)
def test_a_misbehaving_model_answers_nothing(lab, person, mode, why):
    lab.control("model", mode=mode)
    alice = person()
    failed = alice.question(WHY)
    assert failed["state"] == "failed" and why in failed["failure"], failed["failure"]
    path = f"/v1/questions/{failed['id']}/shown"
    assert error(alice.ask("GET", path)) == (409, "no_result")


def test_statements_without_evidence_are_left_out(lab, person):
    lab.control("model", mode="uncited")
    done = person().question(WHY)
    assert done["state"] == "completed" and said(done) == [] and done["answer"]["dropped"]


def test_things_can_still_be_found_while_the_model_is_down(lab, person):
    lab.control("fail", path="^/anthropic", status=529)
    alice = person()
    failed = alice.question(WHY)
    assert failed["state"] == "failed" and "model" in failed["failure"]
    assert "SHOP-12" in [item["place"] for item in alice.look("open", reference="SHOP-12")["items"]]


def test_a_question_can_be_cancelled_and_does_not_hold_up_others(lab, person):
    lab.control("fail", path="^/anthropic", delay=4)
    alice = person()
    slow = alice.submit_question(WHY)
    until(started(alice, slow))
    assert "authorization_removed" in rules(change(alice, 102))
    alice.ask("POST", f"/v1/questions/{slow}/cancel").raise_for_status()
    assert alice.wait(slow)["state"] == "cancelled"
    assert alice.ask("POST", f"/v1/questions/{slow}/cancel").status_code == 409


def test_a_question_of_a_crashed_worker_is_not_asked_again_by_itself(lab, person):
    lab.control("fail", path="^/anthropic", delay=3)
    alice = person()
    question = alice.submit_question(WHY)
    until(started(alice, question))
    lab.stop("worker", kill=True)
    lab.control("recover")
    lab.start("worker")
    ended = alice.wait(question)
    assert ended["state"] == "interrupted" and ended["answer"] is None
    assert said(alice.question(WHY))[0] == STAFF


def test_an_answer_and_what_is_behind_it_outlive_the_api(lab, person):
    alice = person()
    done = alice.question("What did Ilona Varga write to our support?")
    path = f"/v1/questions/{done['id']}"
    assert lab.stop("api") == 0
    lab.start("api")
    lab.ready()
    # The names were only in memory, so they are read again.
    assert "Ilona Varga" in alice.get(f"{path}/names")["names"].values()
    assert alice.get(f"{path}/shown")["shown"]


# --- what a change breaks -----------------------------------------------------------------


def change(someone, number, profile="rules-only", **more):
    return someone.look("impact", profile, reference=f"change {number} in orders", **more)


def test_a_change_is_compared_with_every_repository(person):
    alice = person()
    found = change(alice, 105, "backend")
    assert rules(found) == {"endpoint_removed"} and found["gaps"] == []
    [broken] = [item for item in found["items"] if item["kind"] == "impact"]
    assert "storefront" in broken["text"] and broken["details"]["certainty"] == "indicated"
    assert rules(change(alice, 103, "backend")) == set()
    # Together with the change that follows it, nothing stays broken.
    alone = change(alice, 101)
    both = alice.look(
        "impact", "rules-only", reference="change 101 in orders, change 7 in shipping"
    )
    assert rules(alone) == {"message_field_missing"}
    assert "deployed" in json.dumps(both) and both["gaps"] == []


def test_uncommitted_work_is_compared_before_it_is_pushed(person):
    alice = person()
    path = "src/OrdersController.cs"
    edited = (ROOT / "lab" / "shop" / "orders" / "change-102" / "files" / path).read_text("utf-8")
    body = {
        "profile": "rules-only",
        "lookup": {"tool": "impact", "reference": "main in orders"},
        "pending": [{"path": path, "text": edited}],
    }
    found = alice.ask("POST", "/v1/lookups", json=body).raise_for_status().json()
    assert "authorization_removed" in rules(found)
    [diff] = [item for item in found["items"] if item["kind"] == "diff"]
    assert path in diff["place"]


# --- people who may not -------------------------------------------------------------------


def test_people_without_a_grant_or_a_session_get_nothing(lab, person):
    eve = person("eve", link=False)
    assert eve.get("/v1/me")["profiles"] == [] and eve.get("/v1/accounts") == []
    body = {"profile": "company", "question": WHY}
    assert error(eve.ask("POST", "/v1/questions", json=body)) == (403, "profile_denied")
    body = {"profile": "company", "lookup": {"tool": "search", "about": "orders"}}
    assert error(eve.ask("POST", "/v1/lookups", json=body)) == (403, "profile_denied")
    eve.token = "sim-alice-github-token"
    assert error(eve.ask("GET", "/v1/me")) == (401, "unauthenticated")
    with httpx.Client(trust_env=False) as stranger, pytest.raises(httpx.ConnectError):
        stranger.get(f"{lab.api}/health")


def test_nobody_reads_more_than_their_own_accounts_can(person):
    alice, bob = person(), person("bob")
    assert error(bob.ask("POST", "/v1/accounts/storefront/check"))[0] == 403
    assert rules(change(alice, 105)) == {"endpoint_removed"}
    found = change(bob, 105)
    assert rules(found) == set() and "storefront" in " ".join(found["gaps"])
    assert "src/api.ts" not in json.dumps(found)


# --- systems that fail ----------------------------------------------------------------------


def test_expired_accounts_are_renewed_without_the_person(lab, person):
    alice = person()
    # Two repositories on the same host, which share one sign-in.
    for name in ("orders", "search"):
        alice.ask("DELETE", f"/v1/accounts/{name}").raise_for_status()
    # The end is rounded down to a second, and both have to be linked before it.
    lab.control("live", token_lifetime=3)
    assert sorted(alice.link()) == ["orders", "search"]
    lab.control("live", token_lifetime=3600)
    time.sleep(3)
    done = alice.question(WHY)
    assert said(done)[0] == STAFF and done["answer"]["gaps"] == []
    accounts = {account["name"]: account for account in alice.get("/v1/accounts")}
    assert accounts["orders"]["renewable"] and accounts["search"]["renewable"]


def test_accounts_refused_before_they_expire_are_renewed_too(lab, person):
    alice = person()
    lab.control("sign-out", user="alice", renewable=True)
    done = alice.question(WHY)
    assert said(done)[0] == STAFF and done["answer"]["gaps"] == []
    assert alice.link() == []


def test_sign_ins_that_ended_are_asked_for_again(lab, person):
    alice = person()
    signed_in = {a["name"] for a in alice.get("/v1/accounts") if a["renewable"]}
    lab.control("sign-out", user="alice")
    done = alice.question(WHY)
    assert done["state"] == "completed" and STAFF not in said(done)
    assert "again" in " ".join(done["answer"]["gaps"]), done["answer"]["gaps"]

    def ended():
        accounts = alice.get("/v1/accounts")
        return {a["name"] for a in accounts if a["expires_at"] and not a["renewable"]}

    # Two repositories share the sign-in, so finding out about one is enough for both.
    assert {"orders", "search"} <= ended()
    for name in signed_in:
        refused = error(alice.ask("POST", f"/v1/accounts/{name}/check"))
        assert refused == (403, "account_expired"), name
    assert ended() == signed_in == set(alice.link()) and not ended()
    assert said(alice.question(WHY))[0] == STAFF


def test_the_check_of_the_lab_works_after_sign_ins_ended(lab, person):
    person()
    lab.control("sign-out", user="alice")
    (lab.state / "lab.json").write_text(json.dumps({"port": PORT}), "utf-8")
    command = [sys.executable, "-m", "lab", "--state", str(lab.state), "check"]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "The lab works." in done.stdout


@pytest.mark.parametrize("mode", ["malformed", "refuse", "cut-off"])
def test_what_a_change_breaks_does_not_depend_on_a_model(lab, person, mode):
    lab.control("model", mode=mode)
    before = len([r for r in lab.control("requests") if "/anthropic/" in r["url"]])
    assert "authorization_removed" in rules(change(person(), 102, "backend"))
    after = len([r for r in lab.control("requests") if "/anthropic/" in r["url"]])
    assert before == after


def test_a_lost_database_is_reported_and_recovered_from(lab, person):
    alice = person()
    with httpx.Client(verify=lab.verify, trust_env=False, timeout=60) as web:
        docker("pause", lab.container("mongo"))
        try:
            answer = web.get(f"{lab.api}/ready")
            assert answer.status_code == 503
            checks = answer.json()["checks"]
            assert checks["mongo"] is False and checks["postgres"] is True
            assert web.get(f"{lab.api}/health").status_code == 200
        finally:
            docker("unpause", lab.container("mongo"))
        lab.ready()
    assert said(alice.question(WHY))[0] == STAFF


# --- processes that stop --------------------------------------------------------------------


def test_a_worker_that_is_told_to_stop_hands_its_question_over(lab, person):
    alice = person()
    # It still reads, so no model was asked and nothing is paid for twice.
    lab.control("fail", path="^/gitlab", delay=1)
    question = alice.submit_question(WHY)
    until(lambda: alice.get(f"/v1/questions/{question}")["state"] == "running")
    assert lab.stop("worker") == 0
    assert '"released"' in lab.log("worker")
    lab.control("recover")
    lab.start("worker")
    assert said(alice.wait(question))[0] == STAFF


def test_two_workers_share_the_queue(lab, person):
    alice = person()
    # One worker answers four at once. It must not be done before the other one looks.
    lab.control("fail", path="^/anthropic", delay=2)
    lab.start("worker-2")
    until(lambda: "the worker is starting" in lab.log("worker-2"))
    try:
        questions = [alice.submit_question(WHY) for _ in range(6)]
        assert {alice.wait(question)["state"] for question in questions} == {"completed"}
        # A worker writes to its log only after the answer can be read.
        until(lambda: any(question in lab.log("worker-2") for question in questions))
    finally:
        assert lab.stop("worker-2") == 0


def test_services_cannot_start_as_the_owner_of_the_database(lab):
    lab.changes |= {
        "TURUL_POSTGRES_FILE": str(lab.state / "secrets" / "admin-postgres"),
    }
    try:
        lab.start("worker-3")
        assert lab.running.pop("worker-3").wait(30) == 1
        assert "runtime database role" in lab.log("worker-3")
    finally:
        del lab.changes["TURUL_POSTGRES_FILE"]


# --- after all of it ------------------------------------------------------------------------


def test_nothing_private_left_through_models_or_logs(lab, person):
    """Runs last, and looks at everything the journeys above have caused."""
    person().question(WHY)
    asked = lab.control("requests")
    models = [r for r in asked if "/anthropic/" in r["url"]]
    assert models
    people = ("Varga", "Kovács", "Feld", "Raman", "ilona@", "Bob Hale")
    for request in models:
        text = json.dumps(json.loads(request["body"]), ensure_ascii=False)
        for value in (*CANARIES.values(), *people):
            assert value not in text, value
        # The key of the company or alice's own for models, and no account of another system.
        keys = set(re.findall(r"sim-[\w-]+", json.dumps(request["headers"])))
        assert keys in ({"sim-operator-anthropic-token"}, {"sim-alice-anthropic-token"})
    code = ("OrdersController", "customerId", "storefront")
    secrets = [*CANARIES.values(), *people, *code, "sim-", *lab.passwords.values()]
    for name in ("api", "worker"):
        log = lab.log(name)
        assert len(log.splitlines()) > 3
        assert not [value for value in secrets if value in log]
        assert not re.search(r"eyJ|refresh\.|Traceback", log)
        assert all(json.loads(line)["logger"].startswith("turul") for line in log.splitlines())

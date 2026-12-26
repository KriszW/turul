"""User journeys through real processes: TLS, sign-in, API, worker, databases, systems.

These start the lab on ports of their own. Everything they do goes through the same
doors a person or an operator would use.
"""

import json
import os
import re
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
    # Short enough to see a crashed worker's review being given up.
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


def rules(review):
    return {finding["rule"] for finding in review["result"]["findings"]}


# --- questions --------------------------------------------------------------------------


def test_from_signing_in_to_everything_behind_an_answer(lab, person):
    alice = person()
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
    calls = alice.get("/v1/usage", review=done["id"])["calls"]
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
    mine = alice.wait(first, kind="questions")
    theirs = bob.wait(second, kind="questions")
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
    other = alice.submit("rules-only", 102)
    assert alice.wait(other)["state"] == "completed"
    alice.ask("POST", f"/v1/questions/{slow}/cancel").raise_for_status()
    assert alice.wait(slow, kind="questions")["state"] == "cancelled"
    assert alice.ask("POST", f"/v1/questions/{slow}/cancel").status_code == 409


def test_a_question_of_a_crashed_worker_is_not_asked_again_by_itself(lab, person):
    lab.control("fail", path="^/anthropic", delay=3)
    alice = person()
    question = alice.submit_question(WHY)
    until(started(alice, question))
    lab.stop("worker", kill=True)
    lab.control("recover")
    lab.start("worker")
    ended = alice.wait(question, kind="questions")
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


# --- the main journey of a review ---------------------------------------------------------


def test_from_signing_in_to_reading_every_part_of_a_review(lab, person):
    alice = person(link=False)
    assert alice.get("/v1/me")["subject"] == "alice"
    backend = next(p for p in alice.get("/v1/profiles") if p["name"] == "backend")
    if backend["missing_accounts"]:
        body = {"profile": "backend", "selection": {"change": 102}}
        refused = alice.ask("POST", "/v1/reviews", json=body)
        assert error(refused) == (403, "account_not_linked")
        assert "orders" in refused.json()["error"]["message"]
    alice.link()
    assert alice.ask("POST", "/v1/accounts/orders/check").status_code == 204

    review = alice.review("backend", 102, tickets=["SHOP-12"])
    assert review["state"] == "completed" and "authorization_removed" in rules(review)
    assert {p["source"] for p in review["pins"]} >= {"orders", "shipping", "storefront", "ledger"}
    path = f"/v1/reviews/{review['id']}"

    context = alice.get(f"{path}/context")
    kinds = {fact["provider"] for fact in context["facts"]}
    assert {"tickets", "builds", "releases", "cluster"} <= kinds and not context["gaps"]
    diff = alice.get(f"{path}/diff")
    assert any(row["findings"] for row in diff["rows"])
    graph = alice.get(f"{path}/graph")
    assert any(node["change"] == "changed" for node in graph["nodes"]) and graph["edges"]
    usage = alice.get("/v1/usage", review=review["id"])
    assert usage["calls"] and all(call["status"] == "completed" for call in usage["calls"])
    evidence = alice.get(f"{path}/evidence")
    assert evidence["findings"] and evidence["facts"]
    text = json.dumps(evidence)
    assert not [name for name in ("Orders", "Cancel", ".cs", "shipping") if name in text]


def test_an_endpoint_in_use_elsewhere_and_its_impact_on_another_repository(person):
    review = person().review("backend", 105)
    [finding] = [f for f in review["result"]["findings"] if f["rule"] == "endpoint_removed"]
    assert {item["source"] for item in finding["evidence"]} == {"orders", "storefront"}
    assert finding["assessments"], "the models judged what the rules could only infer"


def test_uncommitted_work_is_reviewed_before_it_is_pushed(person):
    alice = person()
    path = "src/OrdersController.cs"
    edited = (ROOT / "lab" / "shop" / "orders" / "change-102" / "files" / path).read_text("utf-8")
    review = alice.wait(alice.submit_pending("rules-only", "main", {path: edited}))
    assert "authorization_removed" in rules(review)
    diff = alice.get(f"/v1/reviews/{review['id']}/diff")
    assert [file["path"] for file in diff["files"] if file["status"] == "modified"] == [path]


# --- people who may not -------------------------------------------------------------------


def test_people_without_a_grant_or_a_session_get_nothing(lab, person):
    eve = person("eve", link=False)
    assert eve.get("/v1/me")["profiles"] == [] and eve.get("/v1/accounts") == []
    body = {"profile": "backend", "selection": {"change": 101}}
    assert error(eve.ask("POST", "/v1/reviews", json=body)) == (403, "profile_denied")
    eve.token = "sim-alice-github-token"
    assert error(eve.ask("GET", "/v1/me")) == (401, "unauthenticated")
    with httpx.Client(trust_env=False) as stranger, pytest.raises(httpx.ConnectError):
        stranger.get(f"{lab.api}/health")


def test_a_review_never_reads_more_than_its_person_can(lab, person):
    alice, bob = person(), person("bob")
    assert error(bob.ask("POST", "/v1/accounts/storefront/check"))[0] == 403
    refused = bob.review("backend", 101)
    assert refused["state"] == "failed" and "storefront" in refused["failure"]
    assert refused["result"] is None and refused["title"] == ""
    # Alice may read all of it, but reviews are personal.
    mine = alice.review("backend", 101)
    assert error(bob.ask("GET", f"/v1/reviews/{mine['id']}")) == (404, "not_found")


def test_losing_a_grant_closes_old_reviews_at_once(lab, person):
    alice = person()
    review = alice.review("rules-only", 102)
    lab.grant("somebody-else")
    assert error(alice.ask("GET", f"/v1/reviews/{review['id']}"))[0] == 403
    [row] = [r for r in alice.get("/v1/reviews")["reviews"] if r["id"] == review["id"]]
    assert row["withheld"] and row["title"] == "" and row["findings"] is None
    lab.grant("engineers")
    assert alice.get(f"/v1/reviews/{review['id']}")["result"]["findings"]


# --- systems that fail ----------------------------------------------------------------------


def test_expired_accounts_are_renewed_without_the_person(lab, person):
    alice = person()
    # Two repositories on the same host, which share one sign-in.
    for name in ("orders", "search"):
        alice.ask("DELETE", f"/v1/accounts/{name}").raise_for_status()
    lab.control("live", token_lifetime=1)
    assert sorted(alice.link()) == ["orders", "search"]
    lab.control("live", token_lifetime=3600)
    time.sleep(1.5)
    review = alice.review("backend", 102)
    assert review["state"] == "completed", review["failure"]
    assert {"orders", "search"} <= {pin["source"] for pin in review["pins"]}
    accounts = {account["name"]: account for account in alice.get("/v1/accounts")}
    assert accounts["orders"]["renewable"] and accounts["search"]["renewable"]


def test_accounts_refused_before_they_expire_are_renewed_too(lab, person):
    alice = person()
    lab.control("sign-out", user="alice", renewable=True)
    review = alice.review("backend", 102)
    assert review["state"] == "completed", review["failure"]
    assert not review["result"]["coverage"]["context_gaps"]
    assert alice.link() == []


def test_sign_ins_that_ended_are_asked_for_again(lab, person):
    alice = person()
    signed_in = {a["name"] for a in alice.get("/v1/accounts") if a["renewable"]}
    lab.control("sign-out", user="alice")
    review = alice.review("backend", 102)
    assert review["state"] == "failed" and "again" in review["failure"], review["failure"]

    def ended():
        accounts = alice.get("/v1/accounts")
        return {a["name"] for a in accounts if a["expires_at"] and not a["renewable"]}

    # Two repositories share the sign-in, so finding out about one is enough for both.
    assert {"orders", "search"} <= ended()
    for name in signed_in:
        refused = error(alice.ask("POST", f"/v1/accounts/{name}/check"))
        assert refused == (403, "account_expired"), name
    assert ended() == signed_in == set(alice.link()) and not ended()
    assert alice.review("backend", 102)["state"] == "completed"


def test_a_missing_context_system_is_a_gap_and_a_missing_source_a_failure(lab, person):
    alice = person()
    lab.control("fail", path="^/jira", status=500)
    review = alice.review("backend", 102, tickets=["SHOP-12"])
    assert review["state"] == "completed" and "authorization_removed" in rules(review)
    assert any("tickets" in gap for gap in review["result"]["coverage"]["context_gaps"])
    lab.control("recover")
    lab.control("fail", path="^/gitlab.*shipping", status=503)
    failed = alice.review("backend", 106)
    assert failed["state"] == "failed" and "shipping" in failed["failure"]


@pytest.mark.parametrize("mode", ["malformed", "refuse", "cut-off", "uncited", "ungrounded"])
def test_a_misbehaving_model_never_decides_alone(lab, person, mode):
    lab.control("model", mode=mode)
    review = person().review("backend", 102)
    assert review["state"] == "completed" and "authorization_removed" in rules(review)
    assert "protection_weakened" not in rules(review)
    if mode in ("malformed", "refuse", "cut-off"):
        passes = review["result"]["coverage"]["passes"]
        assert {p["status"] for p in passes if p["phase"] == "review"} >= {"failed"}


def test_a_model_outage_leaves_the_rules(lab, person):
    lab.control("fail", path="^/anthropic", status=529)
    alice = person()
    review = alice.review("backend", 102)
    assert review["state"] == "completed" and "authorization_removed" in rules(review)
    calls = alice.get("/v1/usage", review=review["id"])["calls"]
    assert calls and {call["status"] for call in calls} <= {"failed", "unknown"}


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
    assert alice.review("rules-only", 102)["state"] == "completed"


# --- processes that stop --------------------------------------------------------------------


def started(alice, review):
    return lambda: alice.get("/v1/usage", review=review)["calls"]


def test_a_running_review_can_be_cancelled(lab, person):
    lab.control("fail", path="^/anthropic", delay=4)
    alice = person()
    review = alice.submit("backend", 102)
    until(started(alice, review))
    alice.ask("POST", f"/v1/reviews/{review}/cancel").raise_for_status()
    assert alice.wait(review)["state"] == "cancelled"
    assert alice.ask("POST", f"/v1/reviews/{review}/cancel").status_code == 409


def test_a_worker_that_is_told_to_stop_hands_its_review_over(lab, person):
    alice = person()
    lab.control("fail", path="^/gitlab", delay=1)
    review = alice.submit("rules-only", 102)
    until(lambda: alice.get(f"/v1/reviews/{review}")["state"] == "running")
    assert lab.stop("worker") == 0
    assert '"released"' in lab.log("worker")
    lab.control("recover")
    lab.start("worker")
    assert alice.wait(review)["state"] == "completed"


def test_a_crashed_worker_does_not_repeat_what_was_already_paid_for(lab, person):
    lab.control("fail", path="^/anthropic", delay=3)
    alice = person()
    review = alice.submit("backend", 102)
    until(started(alice, review))
    lab.stop("worker", kill=True)
    lab.control("recover")
    lab.start("worker")
    ended = alice.wait(review)
    assert ended["state"] == "interrupted" and ended["result"] is None
    assert alice.review("backend", 102)["state"] == "completed"


def test_two_workers_share_the_queue(lab, person):
    alice = person()
    lab.start("worker-2")
    until(lambda: "the worker is starting" in lab.log("worker-2"))
    try:
        reviews = [alice.submit("rules-only", change) for change in range(101, 107)]
        assert {alice.wait(review)["state"] for review in reviews} == {"completed"}
    finally:
        assert lab.stop("worker-2") == 0


def test_the_api_can_restart_without_anybody_signing_in_again(lab, person):
    alice = person()
    review = alice.review("rules-only", 102)
    began = time.monotonic()
    assert lab.stop("api") == 0
    assert time.monotonic() - began < 10, "an idle client must not hold up a restart"
    lab.start("api")
    lab.ready()
    assert alice.get(f"/v1/reviews/{review['id']}")["result"]["findings"]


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
    person().review("backend", 102)
    asked = lab.control("requests")
    models = [r for r in asked if "/anthropic/" in r["url"]]
    names = ("OrdersController", "customerId", "storefront", "SHOP-", "shop/orders", "alice")
    people = ("Varga", "Kovács", "Feld", "Raman", "ilona@", "Bob Hale")
    kinds = set()
    for request in models:
        told = json.loads(json.loads(request["body"])["messages"][0]["content"])
        kinds.add("question" in told)
        # Reviews hide what code is called. Questions are about it, and hide only people.
        hidden = people if "question" in told else names
        text = json.dumps(json.loads(request["body"]), ensure_ascii=False)
        for value in (*CANARIES.values(), *hidden):
            assert value not in text, value
        assert "sim-operator" in json.dumps(request["headers"])
    assert kinds == {True, False}
    secrets = [*CANARIES.values(), *names[:3], "sim-", *lab.passwords.values()]
    for name in ("api", "worker"):
        log = lab.log(name)
        assert len(log.splitlines()) > 3
        assert not [value for value in secrets if value in log]
        assert not re.search(r"eyJ|refresh\.|Traceback", log)
        assert all(json.loads(line)["logger"].startswith("turul") for line in log.splitlines())

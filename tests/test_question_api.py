"""Questions over the API, from asking to everything that is behind an answer."""

import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from lab.simulator.systems import CANARIES
from tests.conftest import needs_databases
from tests.test_api import OWN, Api, refused
from turul.ask.desks import EACH

pytestmark = needs_databases
WHY = "Why may only staff cancel an order?"
STAFF = "Only an authenticated member of staff may cancel an order."
DEADLINE = "What is the refund deadline?"
MORE = "Why do we give them more than the law asks for?"
VARGA = "What did Ilona Varga write to our support?"
# Everything of a question that can be read once it has an answer.
DETAIL = ("", "/shown", "/sent/1", "/names", "/evidence/e1")


@pytest.fixture
def api(sim, tmp_path, database, artifacts):
    api = Api(sim, tmp_path, database, artifacts)
    yield api
    api.services.desks.close()


def follow(path):
    return path.rsplit("/", 1)[1]


# --- asking -------------------------------------------------------------------------------


def test_a_question_from_asking_to_the_answer(api):
    answer = api.submit_question(f"  {WHY} ")
    asked = answer.json()
    assert (answer.status_code, asked["state"], asked["title"]) == (202, "queued", WHY)
    assert asked["conversation"] == asked["id"] and asked["answer"] is None
    assert api.lab.worker.run_once()
    done = api.get(f"/v1/questions/{asked['id']}").json()
    assert (done["state"], done["failure"], done["progress"]) == ("completed", None, "")
    assert done["answer"]["statements"][0]["text"] == STAFF
    first = done["looked_up"][0]
    assert (first["tool"], first["about"], first["done"]) == ("search", WHY, True)
    assert "e1" in first["found"] and first["gaps"] == []
    cited = {item["id"] for item in done["answer"]["citations"]}
    assert set(done["answer"]["statements"][0]["evidence"]) <= cited
    [row] = api.get("/v1/questions").json()["questions"]
    assert (row["title"], row["statements"], row["withheld"]) == (WHY, 3, False)
    calls = api.get("/v1/usage", question=asked["id"]).json()["calls"]
    assert {call["phase"] for call in calls} == {"ask:1", "ask:2"}


def test_a_repeated_submission_asks_only_once(api):
    first = api.submit_question(WHY, key="question-1")
    again = api.submit_question(WHY, key="question-1")
    assert first.json()["id"] == again.json()["id"]
    refused(api.submit_question(DEADLINE, key="question-1"), 409, "conflict")
    refused(api.submit_question(WHY, key="short"), 422, "invalid")
    assert len(api.get("/v1/questions").json()["questions"]) == 1


def test_who_may_not_use_a_profile_cannot_ask_with_it(api):
    unknown = refused(api.submit_question(WHY, "nothing"), 403, "profile_denied")
    assert refused(api.submit_question(WHY, person="eve"), 403, "profile_denied") == unknown
    assert refused(api.look("search", person="eve", about="orders"), 403, "profile_denied")
    refused(api.get("/v1/profiles/company/sources", "eve"), 403, "profile_denied")
    api.world.grant("alice", without=("mail",))
    refused(api.submit_question(WHY), 403, "provider_denied")
    assert not api.sim.requests or not api.lab.model_requests()


def test_only_the_account_of_the_model_has_to_be_linked(api):
    message = refused(api.submit_question(WHY, "operations"), 403, "account_not_linked")
    assert message == "link an account for personal first"
    linked = api.call("PUT", "/v1/accounts/personal", json={"kind": "bearer", "token": OWN})
    assert linked.status_code == 204
    # Without a ticket system there is still an answer, and it says what is missing.
    assert api.call("DELETE", "/v1/accounts/tickets").status_code == 204
    profiles = {item["name"]: item for item in api.get("/v1/profiles").json()}
    assert profiles["company"]["missing_accounts"] == ["tickets"]
    done = api.get(api.ask(WHY)).json()
    assert done["state"] == "completed"
    assert "link an account for 'tickets' first" in done["answer"]["gaps"]


def test_a_model_account_that_has_ended_has_to_be_linked_again_first(api):
    soon = (datetime.now(UTC) + timedelta(seconds=0.5)).isoformat()
    account = {"kind": "bearer", "token": OWN, "expires_at": soon}
    assert api.call("PUT", "/v1/accounts/personal", json=account).status_code == 204
    time.sleep(0.6)
    refused(api.submit_question(WHY, "operations"), 403, "account_not_linked")
    assert api.get("/v1/questions").json()["questions"] == []


def test_a_profile_without_a_model_only_finds_things(api):
    message = refused(api.submit_question(WHY, "rules-only"), 422, "invalid")
    assert "no model that answers questions" in message
    assert api.look("open", "rules-only", reference="orders/docs/ordering.md").status_code == 200


def test_invalid_questions_say_where_and_not_what(api):
    secret = "hunter2-secret"
    for values in (
        {"question": " "},
        {"question": secret * 1000},
        {"follows": secret},
        {"lookups": [{"tool": secret}]},
        {"lookups": [{"tool": "search", "about": secret * 500}]},
        {"lookups": [{"tool": "search"}] * 7},
        {secret: 1},
        # PostgreSQL has no way to store these.
        {"question": f"{secret}\0"},
        {"lookups": [{"tool": "search", "about": f"{secret}\0"}]},
    ):
        body = {"profile": "company", "question": WHY} | values
        answer = api.call("POST", "/v1/questions", json=body)
        refused(answer, 422, "invalid")
        assert secret not in answer.text
    for raw in (b"", b"{", b"[]", b'"x"', b"\xff\xfe"):
        refused(api.call("POST", "/v1/questions", content=raw), 422, "invalid")
    assert api.get("/v1/questions").json()["questions"] == []


# --- conversations ------------------------------------------------------------------------


def test_a_conversation_is_listed_by_itself(api):
    first = api.ask(DEADLINE)
    api.ask(WHY)
    done = api.get(api.ask(MORE, follows=follow(first))).json()
    assert done["answer"]["statements"][0]["text"].startswith("Because parcels to the islands")
    conversation = api.get(first).json()["conversation"]
    assert done["conversation"] == conversation
    rows = api.get("/v1/questions", conversation=conversation).json()["questions"]
    assert [row["title"] for row in rows] == [MORE, DEADLINE]
    assert len(api.get("/v1/questions").json()["questions"]) == 3
    assert api.get("/v1/questions", conversation=uuid4()).json()["questions"] == []


def test_a_question_can_only_follow_an_answer_of_the_same_person_and_profile(api):
    first = api.submit_question(DEADLINE).json()["id"]
    message = refused(api.submit_question(MORE, follows=first), 409, "not_answered")
    assert "no answer yet" in message
    assert api.lab.worker.run_once()
    refused(api.submit_question(MORE, "backend", follows=first), 422, "invalid")
    refused(api.submit_question(MORE, follows=str(uuid4())), 404, "not_found")
    api.world.link("bob")
    refused(api.submit_question(MORE, person="bob", follows=first), 404, "not_found")
    assert len(api.get("/v1/questions").json()["questions"]) == 1


def test_questions_are_paged_without_gaps_or_repeats(api):
    ids = [api.submit_question(WHY).json()["id"] for _ in range(5)]
    seen, before = [], None
    while True:
        page = api.get("/v1/questions", limit=2, **({"before": before} if before else {})).json()
        seen += [row["id"] for row in page["questions"]]
        before = page["next"]
        if not before:
            break
    assert seen == ids[::-1]


@pytest.mark.parametrize("query", [{"before": "nonsense"}, {"before": "é"}, {"limit": 0}])
def test_pages_that_do_not_exist_are_refused(api, query):
    refused(api.get("/v1/questions", **query), 422, "invalid")


def test_a_question_that_expires_while_it_is_listed_disappears(api, monkeypatch):
    path = api.ask(WHY)
    monkeypatch.setattr(api.lab.database, "contributors", lambda owner, questions: {})
    assert api.get("/v1/questions").json()["questions"] == []
    refused(api.get(path), 404, "not_found")


def test_a_question_can_be_cancelled_even_after_access_was_lost(api):
    path = f"/v1/questions/{api.submit_question(WHY).json()['id']}"
    api.world.grant("bob")
    refused(api.call("POST", f"{path}/cancel", "bob"), 404, "not_found")
    assert api.call("POST", f"{path}/cancel").status_code == 204
    refused(api.call("POST", f"{path}/cancel"), 409, "conflict")
    api.world.grant("alice")
    assert api.get(path).json()["state"] == "cancelled"
    refused(api.get(f"{path}/shown"), 409, "no_result")
    refused(api.get(f"{path}/names"), 409, "no_result")
    assert not api.lab.worker.run_once()


# --- what is behind an answer -------------------------------------------------------------


def test_what_a_model_was_told_can_be_read_exactly(api):
    path = api.ask(WHY)
    bodies = [json.loads(request.body) for request in api.lab.model_requests()]
    for step, body in enumerate(bodies, 1):
        sent = api.get(f"{path}/sent/{step}").json()
        assert (sent["step"], sent["steps"]) == (step, len(bodies))
        assert sent["text"] == body["messages"][0]["content"] and sent["expires_at"]
    refused(api.get(f"{path}/sent/{len(bodies) + 1}"), 404, "not_found")
    refused(api.get(f"{path}/sent/0"), 422, "invalid")
    report = api.get(f"{path}/shown").json()
    done = api.get(path).json()
    assert len(report["shown"]) == done["answer"]["shown"] and report["expires_at"]
    ticket = next(item for item in report["shown"] if item["place"] == "SHOP-12")
    assert {"name": "status", "value": "In Progress"} in ticket["details"]
    assert "Ilona" not in json.dumps(report)


def test_evidence_opens_as_it_is_now_and_as_the_person_sees_it(api):
    path = api.ask(WHY)
    shown = api.get(f"{path}/shown").json()["shown"]
    ticket = next(item for item in shown if item["place"] == "SHOP-12")
    assert "<person:" in ticket["text"]
    found = api.get(f"{path}/evidence/{ticket['id']}").json()
    assert found["gaps"] == [] and found["items"][0]["place"] == "SHOP-12"
    assert "Ilona Varga" in found["items"][0]["text"]
    refused(api.get(f"{path}/evidence/e999"), 404, "not_found")
    refused(api.get(f"{path}/evidence/first"), 422, "invalid")


def test_tokens_are_explained_to_whoever_asked_and_kept_nowhere(api):
    path = api.ask(VARGA)
    done = api.get(path).json()
    token = done["answer"]["asked"].removeprefix("What did ").split(" ")[0]
    report = api.get(f"{path}/names").json()
    assert report["names"][token] == "Ilona Varga" and report["gaps"] == []
    # Somebody else owns nothing here, and without the source the name is gone.
    refused(api.get(f"{path}/names", "bob"), 404, "not_found")
    kept = [api.lab.kept(follow(path), kind) for kind in ("shown", "marks")]
    assert "Varga" not in json.dumps(kept)


def test_names_come_with_what_could_not_be_read_to_find_them(api):
    path = api.ask(VARGA)
    # Asks whether all systems can be read, which is then remembered for a minute.
    assert api.get(path).status_code == 200
    api.sim.failures.append({"path": "/(jira|graph|gmail)", "status": 503})
    answer = api.get(f"{path}/names")
    assert answer.status_code == 200, answer.text
    # The question itself still has the name.
    assert "Ilona Varga" in answer.json()["names"].values()
    assert answer.json()["gaps"] == ["support: a provider answered with HTTP 503"]


def test_evidence_that_was_found_by_a_name_opens_while_the_name_can_be_read(api):
    email = CANARIES["email"]
    wanted = {"tool": "rows", "table": "requests", "sources": ["logs"]}
    chosen = {"field": "Caller", "op": "is", "value": email}
    path = api.ask(f"What did {email} do?", lookups=[{**wanted, "filters": [chosen]}])
    shown = api.get(f"{path}/shown").json()["shown"]
    rows = next(item for item in shown if item["kind"] == "rows")
    assert rows["open"]["filters"][0]["value"].startswith("<email:")
    found = api.get(f"{path}/evidence/{rows['id']}").json()
    assert found["gaps"] == [] and email in json.dumps(found["items"][0]["rows"])
    assert found["items"][0]["open"]["filters"][0]["value"] == email


def test_evidence_that_was_found_by_a_forgotten_name_is_a_gap(api, monkeypatch):
    chosen = {"field": "Caller", "op": "is", "value": CANARIES["email"]}
    wanted = {"tool": "rows", "table": "requests", "sources": ["logs"], "filters": [chosen]}
    path = api.ask("What did this customer do?", lookups=[wanted])
    shown = api.get(f"{path}/shown").json()["shown"]
    rows = next(item for item in shown if item["kind"] == "rows")
    monkeypatch.setattr("turul.api.names", lambda *_: ({}, []))
    found = api.get(f"{path}/evidence/{rows['id']}").json()
    assert found["items"] == [] and "cannot be read again" in found["gaps"][0]


def test_details_that_have_expired_are_reported_and_the_answer_stays(api):
    path = api.ask(WHY)
    api.lab.artifacts._db["shown"].delete_many({})
    api.lab.artifacts._db["sent"].delete_many({})
    for part in DETAIL[1:]:
        refused(api.get(path + part), 410, "expired")
    assert api.get(path).json()["answer"]["statements"]


def test_a_question_exists_only_for_who_asked(api):
    path = api.ask(WHY)
    api.world.link("bob")
    for part in DETAIL:
        refused(api.get(path + part, "bob"), 404, "not_found")
        refused(api.get(f"/v1/questions/{uuid4()}{part}"), 404, "not_found")
    assert api.get("/v1/questions", "bob").json() == {"questions": [], "next": None}
    assert api.get("/v1/usage", "bob").json() == {"calls": [], "totals": []}
    assert api.get("/v1/usage", "bob", question=follow(path)).json()["calls"] == []


def test_usage_is_reported_per_question_and_in_total(api):
    first, second = api.ask(WHY), api.ask(DEADLINE)
    whole = api.get("/v1/usage").json()
    one = api.get("/v1/usage", question=follow(first)).json()
    other = api.get("/v1/usage", question=follow(second)).json()
    assert one["calls"] and {call["question_id"] for call in one["calls"]} == {follow(first)}
    assert len(whole["calls"]) == len(one["calls"]) + len(other["calls"])
    assert {call["status"] for call in whole["calls"]} == {"completed"}
    tokens = [report["totals"][0]["input_tokens"] for report in (whole, one, other)]
    assert tokens[1] and tokens[0] == tokens[1] + tokens[2]
    assert len(api.get("/v1/usage", limit=1).json()["calls"]) == 1
    refused(api.get("/v1/usage", question="nothing"), 422, "invalid")


@pytest.mark.parametrize("how", ["profile", "provider", "host", "account", "binding", "down"])
def test_losing_access_to_one_source_closes_the_whole_answer(api, how):
    path = api.ask(WHY)
    assert api.get(path).status_code == 200
    if how == "profile":
        api.world.grant("alice", profiles=["backend"])
        expected = (403, "profile_denied")
    elif how == "provider":
        api.world.grant("alice", without=("tickets",))
        expected = (403, "provider_denied")
    elif how == "host":
        api.sim.denied.add(("alice", "orders"))
        api.world.time += 61
        expected = (403, "upstream_denied")
    elif how == "account":
        assert api.call("DELETE", "/v1/accounts/orders").status_code == 204
        expected = (403, "account_not_linked")
    elif how == "binding":
        api.world.edit("providers/orders.yaml", "shop/orders", "shop/other")
        api.serve()
        expected = (403, "context_changed")
    else:
        api.sim.failures.append({"path": "/github/repos/shop/orders", "status": 500})
        api.world.time += 61
        expected = (503, "unavailable")
    for part in DETAIL:
        refused(api.get(path + part), *expected)
    [row] = api.get("/v1/questions").json()["questions"]
    assert row["withheld"] and row["title"] == "" and row["statements"] is None
    assert (row["profile"], row["state"]) == ("company", "completed")


def test_the_whole_request_needs_every_system_it_describes(api):
    """It lists the tables of systems that nothing in the answer is from."""
    path = api.ask(DEADLINE)
    owner = api.lab.alice.owner
    used = api.lab.database.contributors(owner, [follow(path)])
    assert "metrics" not in next(iter(used.values()), {})
    assert api.get(f"{path}/sent/1").status_code == 200
    api.world.grant("alice", without=("metrics",))
    assert api.get(path).status_code == 200 and api.get(f"{path}/shown").status_code == 200
    message = refused(api.get(f"{path}/sent/1"), 403, "provider_denied")
    assert "metrics" in message
    # What is read again now needs what the profile needs now.
    refused(api.get(f"{path}/names"), 403, "provider_denied")


# --- looking things up --------------------------------------------------------------------


def test_the_sources_of_a_profile_say_how_they_can_be_asked(api):
    report = api.get("/v1/profiles/company/sources").json()
    found = {item["name"]: item for item in report["sources"]}
    assert report["gaps"] == [] and found["orders"]["tools"] == [
        "search",
        "files",
        "open",
        "related",
        "impact",
        "history",
    ]
    [table] = [item for item in found["logs"]["tables"] if item["name"] == "requests"]
    assert "Message" in table["fields"] and table["timed"]
    api.sim.denied.add(("alice", "storefront"))
    api.world.time += 61
    report = api.get("/v1/profiles/company/sources").json()
    assert len(report["sources"]) == len(found) and "storefront" in " ".join(report["gaps"])


def test_a_lookup_shows_a_person_what_they_may_see_and_no_model(api):
    found = api.look("search", about="Why may only staff cancel?").json()
    assert "SHOP-12" in {item["place"] for item in found["items"]} and found["gaps"] == []
    # Raw, because it is for the person. What the tokenizer needs is not sent.
    found = api.look("open", reference="SHOP-12").json()["items"][0]
    assert "Ilona Varga" in found["text"] and "people" not in found
    assert not api.lab.model_requests() and api.lab.stored() == 0
    # Bob was not in that conversation.
    api.world.link("bob")
    text = json.dumps(
        api.look("search", person="bob", about="refund deadline terms of sale").json()
    )
    assert "SHOP-15" in text and "30 days after the delivery" not in text


def test_uncommitted_work_is_compared_with_every_repository(api):
    orders = api.world.repository("orders")
    source = orders.commits[orders.branches["main"]]["src/OrdersController.cs"].decode()
    work = [
        {"path": "src/OrdersController.cs", "text": source.replace("[Authorize]", "")},
        # More than any other request may have.
        {"path": "docs/long.md", "text": "Nothing new.\n" * 10_000},
    ]
    lookup = {"tool": "impact", "reference": "main in orders"}
    body = {"profile": "company", "lookup": lookup}
    found = api.call("POST", "/v1/lookups", json=body | {"pending": work})
    assert found.status_code == 200, found.text
    rules = {item["details"].get("rule") for item in found.json()["items"]}
    assert "authorization_removed" in rules and api.lab.stored() == 0
    # Without the work there is nothing to compare, and the earlier answer is not used.
    found = api.call("POST", "/v1/lookups", json=body).json()
    assert found["items"] == [] and "in the default branch already" in found["gaps"][0]
    secret = "hunter2-secret"
    for wrong in (
        {"lookup": {"tool": "search", "about": "x"}, "pending": work},
        {"pending": [{"path": f"../{secret}", "text": secret}]},
        {"pending": [{"path": "a.txt", secret: secret}]},
        {"lookup": lookup | {"reference": secret * 100}},
    ):
        answer = api.call("POST", "/v1/lookups", json=body | wrong)
        refused(answer, 422, "invalid")
        assert secret not in answer.text


@pytest.mark.parametrize(
    ("lookup", "words"),
    [
        ({"tool": "open", "reference": "SHOP-9999"}, "no such thing"),
        ({"tool": "impact"}, "say which change"),
        ({"tool": "impact", "reference": "change 999"}, "is not here"),
        ({"tool": "open"}, "say what to open"),
        ({"tool": "search", "about": "orders", "sources": ["nothing"]}, "no such source"),
        ({"tool": "search", "about": "a\0b"}, "null character"),
        ({"tool": "rows", "table": "nothing"}, "no table"),
    ],
)
def test_a_lookup_that_cannot_work_says_why(api, lookup, words):
    found = api.look(**lookup)
    assert found.status_code == 200 and found.json()["items"] == []
    assert words in " ".join(found.json()["gaps"]), found.json()


def test_a_search_says_which_repository_is_missing(api):
    api.sim.denied.add(("alice", "storefront"))
    found = api.look("search", about="cancel an order").json()
    assert found["items"] and "storefront" in " ".join(found["gaps"])
    # A ticket has nothing to do with it.
    assert api.look("open", reference="SHOP-12").json()["gaps"] == []


def test_changing_an_account_changes_what_is_found_at_once(api):
    assert api.look("open", reference="SHOP-12").json()["items"]
    assert api.call("DELETE", "/v1/accounts/tickets").status_code == 204
    found = api.look("open", reference="SHOP-12").json()
    assert found["items"] == [] and "link an account" in " ".join(found["gaps"])
    token = {"kind": "bearer", "token": "sim-alice-jira-token"}
    assert api.call("PUT", "/v1/accounts/tickets", json=token).status_code == 204
    assert api.look("open", reference="SHOP-12").json()["items"]


def test_a_lookup_that_takes_too_long_goes_on_for_the_next_one(api):
    desks = api.services.desks
    patience, desks._patience = desks._patience, 0.2
    api.sim.failures.append({"path": "/jira", "delay": 1, "times": 1})
    message = refused(api.look("open", reference="SHOP-12"), 503, "still_reading")
    assert "Try again" in message
    opened = [*desks._kept.values()]
    desks._patience = patience
    answer = api.look("open", reference="SHOP-12")
    assert answer.json()["items"][0]["place"] == "SHOP-12"
    assert [*desks._kept.values()] == opened


def test_impatient_people_do_not_take_every_place(api):
    assert api.look("open", reference="SHOP-12").status_code == 200
    api.services.desks._patience = 0.05
    api.sim.failures.append({"path": "/jira", "delay": 3})

    def code(number):
        return api.look("open", reference=f"SHOP-{number}").json()["error"]["code"]

    assert [code(number) for number in range(1, EACH + 2)] == [
        *["still_reading"] * EACH,
        "too_many_lookups",
    ]
    # Asking for the same thing again only waits for it.
    assert code(1) == "still_reading"

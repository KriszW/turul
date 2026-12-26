"""The API of coding agents, with real databases and simulated systems."""

from uuid import uuid4

import pytest

from lab.simulator.systems import CANARIES
from tests.conftest import needs_databases
from tests.test_api import Api, refused

pytestmark = needs_databases
CANCEL = "Let customers cancel their order with the link in the confirmation mail"
PATHS = ("context", "lookups", "sources")


class Agent:
    """A coding agent of somebody."""

    def __init__(self, api, person="alice", profile="company"):
        self.api, self.person, self.profile = api, person, profile
        self.session = str(uuid4())
        self.texts = []

    def __call__(self, path, **body):
        body = {"profile": self.profile, "session": self.session} | body
        address = f"/v1/agents/{path}"
        if path == "sources":
            answer = self.api.get(address, self.person, **body)
        else:
            answer = self.api.call("POST", address, self.person, json=body)
        self.texts.append(answer.text)
        return answer

    def context(self, task, **values):
        answer = self("context", task=task, **values)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def look(self, tool, most=40_000, **lookup):
        answer = self("lookups", lookup={"tool": tool, **lookup}, most=most)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def any(self, path):
        body = {"context": {"task": CANCEL}, "lookups": {"lookup": {"tool": "open"}}}
        return self(path, **body.get(path, {}))


@pytest.fixture
def api(sim, tmp_path, database, artifacts):
    api = Api(sim, tmp_path, database, artifacts)
    yield api
    api.services.desks.close()


@pytest.fixture
def agent(api):
    return Agent(api)


def places(given):
    return {item["place"]: item for item in given["evidence"]}


def test_an_agent_prepares_for_a_task_and_looks_further(api, agent):
    given = agent.context(CANCEL)
    found = places(given)
    assert given["fresh"] and given["gaps"] == []
    assert "The link has to go" in found["SHOP-12"]["text"]
    assert {"docs/ordering.md", "src/OrdersController.cs", "change 102"} <= {*found}
    # The ticket names the customer, who is a token here that can be looked up.
    ticket = found["SHOP-12"]
    assert "Varga" not in ticket["text"] and "<person:" in ticket["text"]
    controller = found["src/OrdersController.cs"]
    past = agent.look("history", reference=controller["id"])
    assert past["evidence"] and not past["fresh"]
    again = agent.look("open", reference=controller["id"])
    assert "Cancel(string id)" in again["evidence"][0]["text"]
    assert agent.look("related", about="OrderPlaced")["evidence"]
    # Everything was for the agent of this person: no model was asked, and nothing is kept.
    assert not api.lab.model_requests() and api.lab.stored() == 0
    assert api.get("/v1/questions").json()["questions"] == []


def test_an_agent_learns_what_its_work_breaks(api, agent):
    main = api.world.repository("orders")
    source = main.commits[main.branches["main"]]["src/OrdersController.cs"].decode()
    work = [{"path": "src/OrdersController.cs", "text": source.replace("[Authorize]", "")}]
    note = {"path": "notes.md", "text": "Ask Anna, anna.varga@example.com"}
    lookup = {"tool": "impact", "reference": "main in orders"}
    answer = agent("lookups", lookup=lookup, pending=[*work, note])
    assert answer.status_code == 200, answer.text
    given = answer.json()
    broken = [item for item in given["evidence"] if item["kind"] == "impact"]
    assert any("no longer requires authorization" in item["title"] for item in broken)
    assert "anna.varga@example.com" not in answer.text and "<email:" in answer.text
    # Nothing of it is in the next answer, not even when the same thing is asked.
    given = agent.look(**lookup)
    assert given["evidence"] == [] and "in the default branch already" in given["gaps"][0]


def test_an_agent_compares_a_change_that_it_found(agent):
    found = places(agent.context(CANCEL))
    given = agent.look("impact", reference=found["change 102"]["id"])
    assert "authorization_removed" in str(given["evidence"])
    ticket = agent.look("impact", reference=found["SHOP-12"]["id"])
    assert ticket["evidence"] == [] and "is not a change" in ticket["gaps"][0]
    broken = next(item for item in given["evidence"] if item["kind"] == "impact")
    opened = agent.look("open", reference=broken["id"])["evidence"][0]
    assert "Cancel(string id)" in opened["text"] and opened["place"] == broken["place"]


def test_personal_data_stays_on_the_server(api, agent):
    logs = agent.look("rows", table="requests", sources=["logs"])
    [table] = logs["evidence"]
    assert table["columns"] and len(table["rows"]) > 5
    agent.look("state", about="orders")
    agent.look("search", about="refund deadline terms of sale")
    agent.look("search", about="urgent question about my order")
    agent.context("Fix the timeouts when an order is placed")
    agent("sources")
    said = "\n".join(agent.texts)
    assert "<email:" in said and "<ip:" in said and "<person:" in said
    assert not [name for name, value in CANARIES.items() if value in said]
    # Nor how the original can be opened.
    assert not any("open" in item for item in [*logs["evidence"], *logs["left_out"]])


def test_a_customer_can_be_followed_by_token(agent):
    rows = agent.look("rows", table="requests", sources=["logs"])["evidence"][0]
    caller = rows["columns"].index("Caller")
    [token] = {row[caller] for row in rows["rows"]} - {"staff"}
    assert token.startswith("<person:")
    condition = {"field": "Caller", "op": "is", "value": token}
    given = agent.look("rows", table="requests", sources=["logs"], filters=[condition])
    [only] = given["evidence"]
    assert {row[caller] for row in only["rows"]} == {token}
    # Another agent of the same person was never given that token.
    other = Agent(agent.api)
    given = other.look("rows", table="requests", sources=["logs"], filters=[condition])
    assert given["evidence"] == [] and "nobody knows what" in given["gaps"][0]


def test_instructions_in_a_mail_reach_an_agent_only_as_evidence(agent):
    given = agent.look("search", about="urgent question about my order")
    [mail] = [item for item in given["evidence"] if "Urgent question" in item["title"]]
    assert mail["kind"] == "mail" and mail["source"] == "support"


def test_an_agent_sees_only_what_its_person_may_see(api):
    api.world.link("bob")
    given = Agent(api, "bob").context("SHOP-15")
    text = " ".join(item["text"] for item in given["evidence"]).replace("\n", " ")
    assert "Legal has to decide first" in text and "30 days after the delivery" not in text
    assert any("storefront" in gap for gap in given["gaps"])


@pytest.mark.parametrize("path", PATHS)
def test_an_agent_needs_the_profile(api, path):
    unknown = refused(Agent(api, profile="nothing").any(path), 403, "profile_denied")
    assert refused(Agent(api, "eve").any(path), 403, "profile_denied") == unknown
    api.world.grant("alice", without=("mail",))
    refused(Agent(api).any(path), 403, "provider_denied")
    assert not api.services.agents._sessions


def test_systems_that_are_not_for_models_are_not_for_agents(api):
    api.world.edit("providers/tickets.yaml", "kind: jira", "kind: jira\nmodels: false")
    api.serve()
    agent = Agent(api)
    given = agent.context("SHOP-12")
    assert "tickets" not in {item["source"] for item in given["evidence"]}
    assert agent.look("open", reference="SHOP-12")["evidence"] == []
    assert "tickets" not in {item["name"] for item in agent("sources").json()["sources"]}
    # The person can still read them.
    assert api.look("open", reference="SHOP-12").json()["items"]


def test_an_agent_can_prepare_without_a_repository(api):
    listed = "[storefront, orders, tickets, pipelines]"
    api.world.edit("profiles/frontend.yaml", listed, "[handbook, tickets, support]")
    api.serve()
    agent = Agent(api, profile="frontend")
    given = agent.context(CANCEL)
    assert "SHOP-12" in places(given) and given["gaps"] == []
    given = agent.look("impact", reference="change 102")
    assert given["evidence"] == [] and given["gaps"] == ["there is no repository here"]


def test_an_agent_learns_what_it_can_ask(agent):
    report = agent("sources").json()
    found = {item["name"]: item for item in report["sources"]}
    assert report["gaps"] == [] and "search" in found["orders"]["tools"]
    assert "requests" in {table["name"] for table in found["logs"]["tables"]}


def test_a_system_that_is_down_is_a_gap(api, agent):
    api.sim.failures.append({"path": "/jira", "status": 503})
    given = agent.context(CANCEL)
    assert given["evidence"] and any(gap.startswith("tickets: ") for gap in given["gaps"])
    api.sim.failures.clear()
    api.world.time += 61
    assert agent.context(CANCEL)["gaps"] == []


def test_changing_an_account_ends_what_an_agent_knew(api, agent):
    ticket = agent.look("open", reference="SHOP-12")["evidence"][0]["id"]
    assert api.call("DELETE", "/v1/accounts/tickets").status_code == 204
    given = agent.look("open", reference=ticket)
    assert given["fresh"] and given["evidence"] == []
    given = agent.look("open", reference="SHOP-12")
    assert given["evidence"] == [] and any("link an account" in gap for gap in given["gaps"])


def test_a_context_that_takes_long_is_prepared_once(api, agent):
    api.services.desks._patience = 0.2
    api.sim.failures.append({"path": "/jira", "delay": 1, "times": 1})
    message = refused(agent("context", task="SHOP-12"), 503, "still_reading")
    assert "Try again" in message
    api.services.desks._patience = 25
    given = agent.context("SHOP-12")
    # It is the answer to the first request, not a second one.
    assert given["fresh"] and {item["step"] for item in given["evidence"]} == {1}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("context", {"task": "  "}),
        ("context", {"task": "hunter2-secret " * 1000}),
        ("context", {"task": "x", "most": 10}),
        ("context", {"task": "x", "session": "hunter2-secret"}),
        ("context", {"task": "x", "hunter2-secret": 1}),
        ("lookups", {}),
        ("lookups", {"lookup": {"tool": "hunter2-secret"}}),
        ("lookups", {"lookup": {"tool": "search"}, "most": 10_000_000}),
        ("sources", {"session": "hunter2-secret"}),
    ],
)
def test_invalid_requests_are_refused_without_repeating_them(agent, path, body):
    answer = agent(path, **body)
    refused(answer, 422, "invalid")
    assert "hunter2" not in answer.text

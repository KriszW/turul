from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from lab.simulator.systems import AWS_ACCOUNT, CANARIES
from tests.conftest import BASE, basic
from turul.contracts import AwsCredential
from turul.errors import Denied, NotFound, Unavailable
from turul.providers.cloud import sign
from turul.providers.sdk import FactQuery

CASES = {
    "jira": {"endpoint": f"{BASE}/jira", "projects": ["SHOP"]},
    "azure-boards": {"endpoint": f"{BASE}/azure-devops", "project": "shop"},
    "notion": {"endpoint": f"{BASE}/notion", "pages": ["page-ordering"]},
    "teamcity": {"endpoint": f"{BASE}/teamcity", "build_types": ["Shop_Orders"]},
    "azure-pipelines": {
        "endpoint": f"{BASE}/azure-devops",
        "project": "shop",
        "definitions": [5, 6],
    },
    "octopus": {"endpoint": f"{BASE}/octopus", "space": "Spaces-1", "projects": ["orders"]},
    "aws": {
        "account_id": AWS_ACCOUNT,
        "region": "eu-west-1",
        "tags": {"service": ["orders"]},
        "sts_endpoint": BASE,
        "tagging_endpoint": BASE,
    },
    "azure": {
        "endpoint": f"{BASE}/azure",
        "subscription": "00000000-0000-0000-0000-000000000001",
        "resource_groups": ["shop-prod"],
    },
    "gcp": {"endpoint": f"{BASE}/gcp", "project": "shop-prod"},
    "kubernetes": {
        "endpoint": f"{BASE}/kubernetes",
        "namespace": "shop",
        "workloads": {"orders-api": "orders"},
    },
    "helm": {"endpoint": f"{BASE}/kubernetes", "namespace": "shop"},
    "adx": {
        "endpoint": f"{BASE}/adx",
        "database": "ops",
        "queries": {"errors": {"title": "Errors", "query": "Requests | take 5"}},
    },
    "prometheus": {
        "endpoint": f"{BASE}/prometheus",
        "queries": {"latency": {"title": "Latency", "query": "up"}},
    },
    "microsoft-mail": {"endpoint": f"{BASE}/graph/v1.0"},
    "gmail": {"endpoint": f"{BASE}/gmail/v1"},
    "imap": {"host": "mail.shop.example"},
}


@pytest.mark.parametrize("kind", CASES)
def test_every_context_provider_checks_access_as_the_requesting_user(connect, kind):
    connect(kind, CASES[kind]).check()
    with pytest.raises(Denied):
        connect(kind, CASES[kind], user="eve").check()


@pytest.mark.parametrize("kind", CASES)
def test_every_context_provider_reports_an_outage_as_unknown(connect, sim, kind):
    provider = connect(kind, CASES[kind])
    sim.failures.append({"path": ".", "status": 500, "body": CANARIES["secret"]})
    with pytest.raises(Unavailable) as error:
        provider.check()
    assert CANARIES["secret"] not in str(error.value)


def test_tickets_are_read_by_the_provider_that_owns_the_key(connect):
    jira = connect("jira", CASES["jira"], credential=basic("alice", "sim-alice-jira-token"))
    boards = connect("azure-boards", CASES["azure-boards"])
    query = FactQuery(tickets=("SHOP-12", "77", "OTHER-1"))
    (issue,) = jira.facts(query)
    assert (issue.reference, issue.signal) == ("SHOP-12", "work_open")
    assert "Only staff may cancel" in issue.text
    (item,) = boards.facts(query)
    assert (item.title, item.signal) == ("Rename customer to buyer", "work_done")
    assert item.text == "Use buyer everywhere.\nAll services."
    with pytest.raises(NotFound):
        jira.facts(FactQuery(tickets=("SHOP-404",)))


def test_notion_pages_follow_pagination_and_nesting(connect):
    (page,) = connect("notion", CASES["notion"]).facts(FactQuery())
    assert page.title == "Ordering handbook"
    assert page.text.split("\n") == [
        "Orders are immutable.",
        "  Nested rule.",
        "Cancelling keeps history.",
    ]


def test_markdown_documents_use_the_reviewed_revision_of_their_source(connect, sim):
    orders = connect("github", {"endpoint": f"{BASE}/github", "repository": "shop/orders"})
    options = {"source": "orders", "paths": ["docs/**/*.md"]}
    documents = connect("markdown", options, source=lambda name: orders)
    head = sim.shop["orders"].branches["change/101"]
    (page,) = documents.facts(FactQuery(revisions={"orders": head}))
    assert page.title == "Ordering rules" and page.reference.endswith(head[:12])
    with pytest.raises(NotFound):
        connect("markdown", options | {"paths": ["none/*.md"]}, source=lambda name: orders).facts(
            FactQuery()
        )


def test_builds_match_the_commit_and_logs_are_bounded_and_sensitive(connect, sim):
    teamcity = connect("teamcity", CASES["teamcity"])
    branches = sim.shop["orders"].branches
    (passed,) = teamcity.facts(FactQuery(commits=(branches["change/103"],)))
    assert (passed.signal, passed.text) == ("build_passed", "Tests passed: 212")
    (failed,) = teamcity.facts(FactQuery(commits=(branches["change/102"],)))
    assert failed.signal == "build_failed" and failed.sensitive
    assert "Cancel_requires_staff" in failed.text and CANARIES["email"] in failed.text
    assert len(failed.text) < 21_000
    assert teamcity.facts(FactQuery(commits=("0" * 40,))) == []

    pipelines = connect("azure-pipelines", CASES["azure-pipelines"])
    (broken,) = pipelines.facts(FactQuery(commits=(branches["change/106"],)))
    assert broken.signal == "build_failed" and "dotnet test" in broken.text


def test_a_missing_log_does_not_hide_the_failed_build(connect, sim):
    sim.failures.append({"path": "downloadBuildLog", "status": 404})
    commit = sim.shop["orders"].branches["change/102"]
    (failed,) = connect("teamcity", CASES["teamcity"]).facts(FactQuery(commits=(commit,)))
    assert failed.signal == "build_failed" and "log unavailable" in failed.text


def test_octopus_reports_the_latest_deployment_per_environment(connect):
    production, staging = connect("octopus", CASES["octopus"]).facts(FactQuery())
    assert production.title == "Orders 1.2.0 to Production"
    assert production.signal == "release_failed" and "rollout failed" in production.text
    assert staging.signal == "release_succeeded" and staging.text is None


def test_aws_signature_matches_the_published_test_vector():
    credential = AwsCredential.model_construct(
        access_key_id="AKIDEXAMPLE",
        secret_access_key=_Secret("wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"),
        session_token=_Secret(
            "AQoDYXdzEPT//////////wEXAMPLEtc764bNrC9SAPBSM22wDOk4x4HIZ8j4FZTwdQWLWsKWHGBuFqwAeMic"
            "RXmxfpSPfIeoIYRqTflfKD8YUuwthAx7mSEI/qkPpKPi/kMcGdQrmGdeehM4IC1NtBmUpp2wUE8phUZampK"
            "sburEDy0KPkyQDYwT7WZ0wq5VSXDvp75YU9HFvlRd8Tx6q6fE8YQcHNVXAkiY9q6d+xo0rKwT38xVqr7ZD0"
            "u0iPPkUL64lIZbqBAz+scqKmlzm8FDrypNC9Yjc8fPOLn9FX9KSYvKTr4rvx3iSIlTJabIQwj2ICCR/oLxBA=="
        ),
    )
    moment = datetime(2015, 8, 30, 12, 36, tzinfo=UTC)
    url = "https://example.amazonaws.com/"
    signed = sign(credential, "service", "us-east-1", url, {}, b"", moment)
    assert signed["authorization"].endswith(
        "Signature=85d96828115b5dc0cfc3bd16ad9e210dd772bbebba041836c64533a82be05ead"
    )


class _Secret(str):
    def get_secret_value(self):
        return str(self)


def test_cloud_inventories_follow_pagination_within_their_scope(connect, sim):
    assert [f.title for f in connect("aws", CASES["aws"]).facts(FactQuery())] == [
        "orders-placed",
        "orders-mailer",
    ]
    assert [f.title for f in connect("azure", CASES["azure"]).facts(FactQuery())] == [
        "shop-bus",
        "shop-bus-dr",
    ]
    assert [f.title for f in connect("gcp", CASES["gcp"]).facts(FactQuery())] == [
        "orders",
        "orders-copy",
    ]
    sim.live["aws_account"] = "999999999999"
    with pytest.raises(Denied) as error:
        connect("aws", CASES["aws"]).facts(FactQuery())
    assert error.value.code == "wrong_account"


def test_kubernetes_reports_key_names_but_never_values(connect, sim):
    provider = connect("kubernetes", CASES["kubernetes"])
    (workload,) = provider.facts(FactQuery())
    assert workload.keys == ["DB_URL", "LOG_LEVEL", "OWNER"] and workload.keys_complete
    assert workload.source == "orders" and workload.signal == "workload_ready"
    assert workload.attributes["services"] == "orders"
    assert not any(value in workload.model_dump_json() for value in CANARIES.values())
    sim.live |= {"secret_env": True, "ready": 1}
    (workload,) = provider.facts(FactQuery())
    assert not workload.keys_complete and workload.signal == "workload_degraded"


def test_helm_refuses_a_cluster_that_returns_secret_data(connect, sim):
    (release,) = connect("helm", CASES["helm"]).facts(FactQuery())
    assert (release.title, release.attributes["revision"]) == ("orders", 2)
    sim.live["full_secrets"] = True
    with pytest.raises(Unavailable):
        connect("helm", CASES["helm"]).facts(FactQuery())


def test_telemetry_runs_only_named_read_only_queries(connect, sim):
    (errors,) = connect("adx", CASES["adx"]).facts(FactQuery())
    assert errors.sensitive and "cancel" in errors.text
    (latency,) = connect("prometheus", CASES["prometheus"]).facts(FactQuery())
    assert latency.sensitive and latency.attributes == {"series": 2, "maximum": 0.42}
    sim.live["adx_partial"] = True
    with pytest.raises(Unavailable):
        connect("adx", CASES["adx"]).facts(FactQuery())
    command = {"drop": {"title": "x", "query": " .drop table Requests"}}
    with pytest.raises(ValidationError):
        connect("adx", CASES["adx"] | {"queries": command})

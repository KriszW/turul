"""Builds and deployments as people open them: TeamCity, Azure Pipelines and Octopus."""

import pytest

from lab.simulator.systems import CANARIES
from tests.test_context_providers import CASES
from turul.errors import Denied, NotFound
from turul.providers.sdk import FactQuery

FAILED = {
    "teamcity": "teamcity build 4242",
    "azure-pipelines": "azure pipelines build 901",
    "octopus": "Deployments-3",
}
LOGS = {
    "teamcity": "downloadBuildLog",
    "azure-pipelines": r"/logs/\d+$",
    "octopus": "/raw$",
}


def test_the_latest_builds_are_listed_without_their_logs(connect, sim):
    passed, failed = connect("teamcity", CASES["teamcity"]).facts(FactQuery())
    assert (passed.title, passed.signal) == ("Build 18 of Shop_Orders", "build_passed")
    assert failed.signal == "build_failed" and "Cancel_requires_staff" in failed.text
    assert failed.at and failed.people[0].name == "Marcus Feld"
    broken, good = connect("azure-pipelines", CASES["azure-pipelines"]).facts(FactQuery())
    assert (broken.reference, good.reference) == (
        "azure pipelines build 901",
        "azure pipelines build 900",
    )
    assert broken.text == "failed: dotnet test" and good.text is None
    assert not [r for r in sim.requests if "Log" in r.path or "/logs/" in r.path]


def test_a_failed_build_is_opened_with_its_whole_log(connect):
    failed = connect("teamcity", CASES["teamcity"]).item("teamcity build 4242")
    assert failed.sensitive and failed.text.count("compiling") == 5000
    assert "restoring packages" in failed.text and CANARIES["secret"] in failed.text
    broken = connect("azure-pipelines", CASES["azure-pipelines"]).item("azure pipelines build 901")
    assert broken.sensitive and broken.text.split("\n") == [
        "failed: dotnet test",
        f"##[error] assertion failed for {CANARIES['email']}",
        "succeeded: dotnet build",
        "Build succeeded.",
        "skipped: publish",
    ]


def test_a_build_that_passed_or_runs_has_a_log_too(connect, sim):
    teamcity = connect("teamcity", CASES["teamcity"])
    assert teamcity.item("teamcity build 4243").text.endswith("Tests passed: 212\n")
    sim.live["running_build"] = 4243
    running = teamcity.item("teamcity build 4243")
    assert running.signal == "build_running" and "restoring packages" in running.text


def test_a_deployment_is_opened_with_its_notes_and_log(connect):
    octopus = connect("octopus", CASES["octopus"])
    failed = octopus.item("Deployments-3")
    assert failed.title == "Orders 1.2.0 to Production" and failed.signal == "release_failed"
    assert "Release notes:\nAdds an index on order_totals" in failed.text
    assert "Waiting for a lock on order_totals, held by session 4711" in failed.text
    assert failed.people[0].name == "mfeld"
    # The listing has only the latest one of each environment.
    assert "Deployments-1" not in [fact.reference for fact in octopus.facts(FactQuery())]
    older = octopus.item("Deployments-1")
    assert older.signal == "release_succeeded" and "completed successfully" in older.text


@pytest.mark.parametrize(
    ("kind", "reference"),
    [
        ("teamcity", "teamcity build 4300"),
        ("teamcity", "teamcity build 1"),
        ("teamcity", "teamcity build 4242,count:9"),
        ("teamcity", "4242"),
        ("azure-pipelines", "azure pipelines build 902"),
        ("azure-pipelines", "azure pipelines build 1"),
        ("azure-pipelines", "azure pipelines build ../../git"),
        ("azure-pipelines", ""),
        ("octopus", "Deployments-9"),
        ("octopus", "Deployments-77"),
        ("octopus", "all"),
        ("octopus", ""),
    ],
)
def test_builds_and_deployments_out_of_scope_cannot_be_opened(connect, kind, reference):
    with pytest.raises(NotFound):
        connect(kind, CASES[kind]).item(reference)


@pytest.mark.parametrize("kind", FAILED)
def test_logs_need_the_access_of_the_person(connect, kind):
    with pytest.raises(Denied):
        connect(kind, CASES[kind], user="eve").item(FAILED[kind])


@pytest.mark.parametrize("kind", FAILED)
def test_an_operator_can_leave_logs_out(connect, sim, kind):
    found = connect(kind, CASES[kind] | {"logs": False}).item(FAILED[kind])
    assert not any(value in found.model_dump_json() for value in CANARIES.values())
    assert not [r for r in sim.requests if "Log" in r.path or r.path.endswith("/raw")]


@pytest.mark.parametrize("kind", FAILED)
def test_a_log_that_cannot_be_read_is_named(connect, sim, kind):
    sim.failures.append({"path": LOGS[kind], "status": 500})
    found = connect(kind, CASES[kind]).item(FAILED[kind])
    assert "[log unavailable: a provider answered with HTTP 500]" in found.text


@pytest.mark.parametrize("kind", ["teamcity", "octopus"])
def test_a_long_log_says_that_its_beginning_is_missing(connect, monkeypatch, kind):
    monkeypatch.setattr("turul.providers.delivery.MAX_LOG", 90)
    text = connect(kind, CASES[kind]).item(FAILED[kind]).text
    assert "[the beginning of this log is not shown]\n" in text
    # It continues with a whole line.
    kept = text.partition("not shown]\n")[2]
    assert kept.startswith(("token=", "rollout failed"))

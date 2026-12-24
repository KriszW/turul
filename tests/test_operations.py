import logging

import httpx
import pytest

import turul.providers.operations  # noqa: F401 - register the adapters
from turul.providers import ProviderError, fetch

BASE = "https://operations.test/root"
TOKEN = "delegated-test"
CANARY = "private-message"
COMMIT = "a" * 40
FINISHED = "2026-12-24T12:00:00+00:00"
TEAM = {"build_type": "App_Build"}
PIPELINE = {"project": "App One", "definition_id": 31}
OCTOPUS = {"space_id": "Spaces-1", "project_id": "Projects-3", "environment_id": "Environments-5"}
BUILD = {
    "id": 7,
    "buildTypeId": "App_Build",
    "status": "FAILURE",
    "finishDate": "20261224T130000+0100",
    "revisions": {"revision": [{"version": COMMIT}, {"version": CANARY}]},
    "testOccurrences": {"count": 6, "failed": 2, "href": CANARY},
}
RUN = {
    "id": 9,
    "project": {"name": "App One"},
    "definition": {"id": 31},
    "result": "partiallySucceeded",
    "finishTime": "2026-12-24T12:00:00Z",
    "sourceVersion": COMMIT,
    "requestedBy": CANARY,
}
DEPLOYMENT = {
    "SpaceId": "Spaces-1",
    "ProjectId": "Projects-3",
    "EnvironmentId": "Environments-5",
    "Id": "Deployments-4",
    "ReleaseId": "Releases-8",
    "TaskId": "ServerTasks-2",
    "Created": FINISHED,
    "Comments": CANARY,
}


@pytest.fixture
def api(monkeypatch):
    calls, replies = [], []

    def handle(request):
        calls.append(request)
        assert str(request.url).startswith(BASE + "/")
        assert TOKEN not in str(request.url)
        if request.url.path.startswith("/root/api/Spaces-"):
            assert request.headers["X-Octopus-ApiKey"] == TOKEN
            assert "Authorization" not in request.headers
        else:
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        reply = replies.pop(0)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda *, trust_env: httpx.MockTransport(handle)
    )
    return calls, replies


async def test_teamcity_aggregates_without_exposing_log_or_upstream_fields(api, caplog):
    calls, replies = api
    replies.extend(
        [
            {"build": [BUILD]},
            httpx.Response(200, text=f"error ERROR {CANARY}\r\nok\n[Warning] {TOKEN}"),
        ]
    )
    with caplog.at_level(logging.DEBUG):
        result = await fetch("teamcity", BASE, {**TEAM, "include_logs": True, "limit": 1}, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "kind": "build",
                "provider": "teamcity",
                "scope": TEAM,
                "id": 7,
                "status": "failed",
                "finished_at": FINISHED,
                "revisions": [COMMIT],
                "tests": {"count": 6, "failed": 2},
                "log": {"lines": 3, "error_lines": 1, "warning_lines": 1},
            }
        ],
    }
    assert CANARY not in caplog.text and TOKEN not in caplog.text
    assert [r.url.path for r in calls] == ["/root/app/rest/builds", "/root/downloadBuildLog.html"]
    assert calls[0].url.params["locator"] == "buildType:(id:App_Build),state:finished,count:1"
    assert calls[1].url.params["buildId"] == "7"


async def test_azure_pipeline_combines_logs_without_following_links(api):
    calls, replies = api
    replies.extend(
        [
            {"value": [RUN]},
            {"value": [{"id": 2, "url": "https://other.test"}, {"id": 4}]},
            httpx.Response(200, text=f"##[error]{CANARY}\n"),
            httpx.Response(200, text=f"##[warning]{CANARY}\nerrors: 2"),
        ]
    )
    result = await fetch("azure-pipelines", BASE, {**PIPELINE, "include_logs": True}, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "kind": "build",
                "provider": "azure-pipelines",
                "scope": PIPELINE,
                "id": 9,
                "status": "partial",
                "finished_at": FINISHED,
                "revisions": [COMMIT],
                "log": {"lines": 3, "error_lines": 2, "warning_lines": 1},
            }
        ],
    }
    base = "/root/App One/_apis/build/builds"
    assert [r.url.path for r in calls] == [
        base + p for p in ("", "/9/logs", "/9/logs/2", "/9/logs/4")
    ]
    assert all(r.method == "GET" and r.url.params["api-version"] == "7.1" for r in calls)
    assert calls[0].url.params["definitions"] == "31"
    assert calls[0].url.params["$top"] == "5"


async def test_revoked_log_access_fails_entire_read_then_metadata_only_recovers(api):
    calls, replies = api
    replies.extend(
        [
            {"value": [RUN]},
            {"value": [{"id": 1}, {"id": 2}]},
            httpx.Response(200, text=CANARY),
            httpx.Response(403, text=CANARY),
            {"value": [RUN]},
        ]
    )
    with pytest.raises(ProviderError, match="403") as error:
        await fetch("azure-pipelines", BASE, {**PIPELINE, "include_logs": True}, TOKEN)
    assert CANARY not in str(error.value)
    result = await fetch("azure-pipelines", BASE, PIPELINE, TOKEN)
    assert len(calls) == 5
    assert "log" not in result["facts"][0]


async def test_octopus_deployment_and_task_are_scoped(api):
    calls, replies = api
    replies.extend(
        [
            {"Items": [DEPLOYMENT]},
            {
                "Id": "ServerTasks-2",
                "SpaceId": "Spaces-1",
                "State": "Success",
                "Description": CANARY,
            },
        ]
    )
    result = await fetch("octopus", BASE, OCTOPUS, TOKEN)
    assert result == {
        "sensitive": True,
        "facts": [
            {
                "kind": "deployment",
                "provider": "octopus",
                "scope": OCTOPUS,
                "id": "Deployments-4",
                "release_id": "Releases-8",
                "created_at": FINISHED,
                "status": "succeeded",
            }
        ],
    }
    assert [r.url.path for r in calls] == [
        "/root/api/Spaces-1/deployments",
        "/root/api/Spaces-1/tasks/ServerTasks-2",
    ]
    assert dict(calls[0].url.params) == {
        "projects": "Projects-3",
        "environments": "Environments-5",
        "take": "5",
    }


@pytest.mark.parametrize(
    "kind, options, response",
    [
        ("teamcity", TEAM, {"build": [{**BUILD, "buildTypeId": CANARY}]}),
        ("teamcity", TEAM, {"build": [BUILD, BUILD]}),
        ("teamcity", TEAM, {"build": [{**BUILD, "testOccurrences": {"count": -1}}]}),
        ("azure-pipelines", PIPELINE, {"value": [{**RUN, "project": {"name": CANARY}}]}),
        ("azure-pipelines", PIPELINE, {"value": [{**RUN, "definition": {"id": 32}}]}),
        ("azure-pipelines", PIPELINE, {"value": [{**RUN, "id": True}]}),
        ("octopus", OCTOPUS, {"Items": [{**DEPLOYMENT, "EnvironmentId": "Environments-6"}]}),
        ("octopus", OCTOPUS, {"Items": [{**DEPLOYMENT, "TaskId": "../other"}]}),
    ],
)
async def test_reject_bad_history_before_dependent_reads(api, kind, options, response):
    calls, replies = api
    replies.append(response)
    if kind != "octopus":
        options = {**options, "include_logs": True}
    with pytest.raises(ProviderError) as error:
        await fetch(kind, BASE, options, TOKEN)
    assert CANARY not in str(error.value) and len(calls) == 1


@pytest.mark.parametrize(
    "kind, options",
    [
        ("teamcity", {"build_type": "App,count:10"}),
        ("teamcity", {**TEAM, "limit": 11}),
        ("azure-pipelines", {**PIPELINE, "project": "../outside"}),
        ("azure-pipelines", {**PIPELINE, "definition_id": 0}),
        ("octopus", {**OCTOPUS, "project_id": "Projects-3,Projects-4"}),
    ],
)
async def test_bad_options_never_connect(api, kind, options):
    calls, _ = api
    with pytest.raises(ProviderError):
        await fetch(kind, BASE, options, TOKEN)
    assert not calls

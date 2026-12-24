import logging

import httpx
import pytest
from pydantic import Field

from turul.providers import Facts, Options, ProviderError, fetch, kinds, register, sdk

BASE = "https://ecp.test/root"
TOKEN = "delegated-access"


@pytest.fixture
def api(monkeypatch):
    calls = []
    replies = []

    def handle(request):
        calls.append(request)
        assert str(request.url).startswith(BASE + "/")
        reply = replies.pop(0)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda *, trust_env, verify: httpx.MockTransport(handle)
    )
    return calls, replies


@pytest.fixture
def extension(monkeypatch):
    class Scope(Options):
        project: str = Field(min_length=1)

    monkeypatch.setattr(sdk, "_adapters", sdk._adapters.copy())

    @register("example", Scope)
    async def example(reader, scope, revision):
        return Facts(facts=[await reader.json("/items", params={"project": scope.project})])

    yield "example"
    kinds.remove("example")


async def test_extension_is_scoped_and_defaults_sensitive(api, extension, caplog):
    calls, replies = api
    replies.append({"id": 4})
    with caplog.at_level(logging.INFO):
        result = await fetch(extension, BASE, {"project": "context-private"}, TOKEN)
    assert result == {"facts": [{"id": 4}], "sensitive": True}
    assert calls[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert calls[0].url.params["project"] == "context-private"
    assert TOKEN not in caplog.text and "context-private" not in caplog.text


async def test_wrong_extension_result_is_rejected(api, extension):
    @register("broken", Options, result=sdk.Snapshot)
    async def broken(reader, options, revision):
        return Facts(facts=[])

    try:
        with pytest.raises(ProviderError, match="provider result"):
            await fetch("broken", BASE, {}, TOKEN)
        assert not api[0]
    finally:
        kinds.remove("broken")


async def test_invalid_inputs_never_connect(api, extension):
    calls, _ = api
    for url, token, options in [
        (BASE, "  ", {"project": "abc"}),
        ("https://user:pass@ecp.test", TOKEN, {"project": "abc"}),
        ("http://ecp.test", TOKEN, {"project": "abc"}),
        (BASE + "?secret=1", TOKEN, {"project": "abc"}),
        (BASE, TOKEN, {"project": "abc", "token": TOKEN}),
    ]:
        with pytest.raises(ProviderError):
            await fetch(extension, url, options, token)
    assert not calls


@pytest.mark.parametrize("status", [302, 401, 403, 500])
async def test_no_redirect_or_upstream_error_disclosure(api, extension, status):
    calls, replies = api
    replies.append(httpx.Response(status, headers={"location": "https://other.test"}, text=TOKEN))
    with pytest.raises(ProviderError, match=str(status)) as error:
        await fetch(extension, BASE, {"project": "p"}, TOKEN)
    assert len(calls) == 1 and TOKEN not in str(error.value)


async def test_aborts_oversize_stream_before_parsing(api, extension):
    class Oversize(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(5):
                yield b"x" * sdk.MIB
            pytest.fail("Unbounded read")

    _, replies = api
    replies.append(httpx.Response(200, stream=Oversize()))
    with pytest.raises(ProviderError, match="too large"):
        await fetch(extension, BASE, {"project": "p"}, TOKEN)


@pytest.mark.parametrize(
    "kind,options",
    [
        ("github", {"owner": "org", "repo": "repo"}),
        ("gitlab", {"project": "org/repo"}),
        ("azure-repos", {"project": "org", "repo": "repo"}),
        ("perforce", {"depot": "//depot/main"}),
    ],
)
async def test_revision_pinned_files(api, kind, options):
    calls, replies = api
    sha = "a" * 40
    if kind == "perforce":
        sha = "42"
    metadata = {
        "github": [{"sha": sha}],
        "gitlab": {"id": sha},
        "azure-repos": {"commitId": sha},
        "perforce": {
            "data": {"filename": "//depot/main/lib.py", "fileRevision": "#3", "changeId": 40}
        },
    }
    replies.extend([metadata[kind], httpx.Response(200, content=b"code")])
    result = await fetch(kind, BASE, {**options, "paths": ["lib.py"]}, "user:ticket", sha)
    assert result == {"files": {"lib.py": "code"}, "revision": sha}
    assert ("v=3" if kind == "perforce" else sha) in str(calls[-1].url)
    replies.append(metadata[kind])
    with pytest.raises(ProviderError):
        await fetch(kind, BASE, {**options, "paths": ["../private"]}, "user:ticket", sha)
    assert len(calls) == (2 if kind == "perforce" else 3)


@pytest.mark.parametrize(
    "kind,options,good,bad",
    [
        (
            "jira",
            {"issue": "APP-42"},
            {
                "key": "APP-42",
                "fields": {"summary": "ready", "status": {"name": "todo"}, "updated": "now"},
            },
            {"key": "APP-43"},
        ),
        (
            "azure-boards",
            {"project": "Shop", "item": 3},
            {
                "id": 3,
                "fields": {
                    "System.Title": "ready",
                    "System.TeamProject": "Shop",
                    "System.State": "New",
                    "System.ChangedDate": "now",
                },
            },
            {"id": 4},
        ),
        (
            "notion",
            {"page": "a" * 32},
            {
                "has_more": False,
                "results": [
                    {
                        "id": "b" * 32,
                        "parent": {"page_id": "a" * 32},
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"plain_text": "ready"}]},
                        "last_edited_time": "now",
                    }
                ],
            },
            {"has_more": True},
        ),
    ],
)
async def test_work_facts_are_scoped(api, kind, options, good, bad):
    calls, replies = api
    replies.extend([good, {**good, **bad}])
    facts = await fetch(kind, BASE, options, TOKEN)
    assert facts["sensitive"] and "ready" in facts["facts"][0].values()
    assert calls[0].headers["Authorization"] == "Bearer " + TOKEN
    with pytest.raises(ProviderError):
        await fetch(kind, BASE, options, TOKEN)

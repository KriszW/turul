import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, create_autospec
from uuid import uuid4

import httpx2 as httpx
import pytest
from copilot import CopilotClient, CopilotSession, SessionEvent, SessionEventType
from copilot.session_events import (
    AssistantMessageData,
    AssistantUsageCopilotUsage,
    AssistantUsageData,
)

from turul import inference
from turul.privacy import Aliases

CANARY = "unsafe@example.invalid"


async def run(provider, records, rule="removed_symbol"):
    return await inference.assess(
        provider,
        "test-model",
        "user-credential",
        [{"kind": "removed", "path": CANARY, "impact": [CANARY]}],
        [
            {
                "rule": rule,
                "path": CANARY,
                "severity": "medium",
                "evidence": [CANARY],
                "detail": CANARY,
            }
        ],
        "review",
        records.append,
        Aliases(),
    )


@pytest.mark.parametrize(
    "answer", ['{"accepted":[0]}', '{"accepted":[1]}', '{"accepted":[true]}', "invalid"]
)
async def test_anthropic_sdk_transport(monkeypatch, answer):
    async def respond(request):
        assert request.headers.get("authorization") == "Bearer user-credential"
        assert CANARY.encode() not in request.content
        assert b"removed_symbol" in request.content
        return httpx.Response(
            200,
            json={
                "id": "msg_01",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": answer}],
                "model": "test-model",
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 60, "output_tokens": 9, "cache_read_input_tokens": 20},
            },
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        inference,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw),
    )
    records = []
    if answer == '{"accepted":[0]}':
        assert await run("anthropic", records) == [0]
    else:
        with pytest.raises(ValueError):
            await run("anthropic", records)
    assert records[0]["cache_read"] == 20 and records[0]["output_tokens"] == 9
    assert CANARY not in json.dumps(records)


async def test_session_isolation_and_per_call_billing(monkeypatch):
    client = create_autospec(CopilotClient)
    session = create_autospec(CopilotSession, instance=True)
    client.return_value.create_session.return_value = session
    monkeypatch.setattr(inference, "CopilotClient", client)

    async def reply(prompt, timeout):
        assert CANARY not in prompt
        opts = client.return_value.create_session.call_args.kwargs
        assert opts["available_tools"] == [] and not opts["enable_file_hooks"]
        assert (
            opts["on_permission_request"](None, None).__class__.__name__
            == "PermissionDecisionReject"
        )
        usage = AssistantUsageData(
            "test-model",
            input_tokens=100,
            output_tokens=20,
            copilot_usage=AssistantUsageCopilotUsage(total_nano_aiu=200),
        )
        event = SessionEvent(usage, uuid4(), datetime.now(UTC), SessionEventType.ASSISTANT_USAGE)
        opts["on_event"](event)
        opts["on_event"](event)
        return SessionEvent(
            AssistantMessageData('{"accepted":[]}', "a"),
            uuid4(),
            datetime.now(UTC),
            SessionEventType.ASSISTANT_MESSAGE,
        )

    session.send_and_wait.side_effect = reply
    records = []
    assert await run("copilot", records) == []
    assert len(records) == 1 and records[0]["nano_aiu"] == 200
    assert client.call_args.kwargs["mode"] == "empty"
    client.return_value.stop.assert_awaited_once()


async def test_fail_closed_before_sdk(monkeypatch):
    forbidden = AsyncMock()
    monkeypatch.setattr(inference, "_anthropic", forbidden)
    with pytest.raises(ValueError):
        await run("anthropic", [], CANARY)
    forbidden.assert_not_called()

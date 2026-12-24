"""One approved prompt per pass, no agent tool access or CLI parsing."""

import json
import os
import tempfile
import time
from uuid import uuid4

from anthropic import AsyncAnthropic
from copilot import CopilotClient, SessionEventType
from copilot.generated.rpc import PermissionDecisionReject
from httpx2 import AsyncClient
from pydantic import Field

from turul.config import Strict
from turul.privacy import Aliases
from turul.transport import tls

PROMPTS = {
    "review": "Select credible introduced regressions based on before/after and affected links.",
    "verify": "Challenge each hypothesis. Reject unsupported links or changes with no affected caller.",
}
FORMAT = ' Return only JSON {"accepted":[0,1]} with supported zero-based indexes, [] if none.'


class Decision(Strict):
    accepted: list[int] = Field(max_length=5000)


async def _anthropic(token, model, prompt, record):
    url = os.environ.get("TURUL_ANTHROPIC_URL", "https://api.anthropic.com")
    if not url.startswith("https://"):
        raise ValueError("Expected HTTPS inference endpoint")
    async with AsyncAnthropic(
        api_key=token,
        max_retries=0,
        timeout=90,
        base_url=url,
        http_client=AsyncClient(trust_env=False, follow_redirects=False, verify=tls()),
    ) as client:
        result = await client.messages.create(
            model=model, max_tokens=4096, messages=[{"role": "user", "content": prompt}]
        )
        usage = result.usage
        record(
            id=result.id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=usage.cache_read_input_tokens,
            cache_write=usage.cache_creation_input_tokens,
        )
        if (
            result.stop_reason != "end_turn"
            or len(result.content) != 1
            or result.content[0].type != "text"
        ):
            raise ValueError("Incomplete model response")
        return result.content[0].text


async def _copilot(token, model, prompt, record):
    def event(e):
        if e.type != SessionEventType.ASSISTANT_USAGE:
            return
        u = e.data
        record(
            id=u.api_call_id or str(e.id),
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read=u.cache_read_tokens,
            cache_write=u.cache_write_tokens,
            reasoning_tokens=u.reasoning_tokens,
            nano_aiu=u.copilot_usage.total_nano_aiu if u.copilot_usage else None,
        )

    with tempfile.TemporaryDirectory() as home:
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
        env.update(HOME=home, USERPROFILE=home)
        client = CopilotClient(
            mode="empty",
            github_token=token,
            use_logged_in_user=False,
            working_directory=home,
            base_directory=home,
            env=env,
        )
        try:
            session = await client.create_session(
                model=model,
                available_tools=[],
                tools=[],
                mcp_servers={},
                on_event=event,
                on_permission_request=lambda *_: PermissionDecisionReject(),
                enable_config_discovery=False,
                skip_custom_instructions=True,
                enable_skills=False,
                enable_file_hooks=False,
                enable_host_git_operations=False,
                enable_session_store=False,
                skip_embedding_retrieval=True,
                included_builtin_agents=[],
                system_message={"mode": "replace", "content": "Review structural facts only."},
            )
            result = await session.send_and_wait(prompt, timeout=90)
            if not result or result.type != SessionEventType.ASSISTANT_MESSAGE:
                raise ValueError("Missing model decision")
            return result.data.content
        finally:
            await client.stop()


async def assess(provider, model, token, changes, candidates, phase, record, aliases: Aliases):
    if not token.strip() or not model.strip():
        raise ValueError("Explicit model authorization required")
    safe = aliases.project(changes, candidates)
    prompt = PROMPTS[phase] + FORMAT + "\n" + json.dumps(safe, separators=(",", ":"))
    invoke = {"anthropic": _anthropic, "copilot": _copilot}[provider]
    started = time.monotonic()
    seen = set()

    def emit(**values):
        if values["id"] in seen:
            return
        seen.add(values["id"])
        record(
            {
                "provider": provider,
                "model": model,
                "input_tokens": None,
                "output_tokens": None,
                "cache_read": None,
                "cache_write": None,
                "nano_aiu": None,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                **values,
            }
        )

    try:
        text = await invoke(token, model, prompt, emit)
    finally:
        if not seen:
            emit(id=uuid4().hex)
    indexes = Decision.model_validate_json(text).accepted
    if any(i < 0 or i >= len(candidates) for i in indexes):
        raise ValueError("Out of range model decision")
    return sorted(set(indexes))

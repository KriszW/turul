"""A stand-in for a model behind the Anthropic Messages wire format.

It answers questions from the evidence it is sent, see ``reader``.
``Simulator.model["mode"]`` selects well-behaved and misbehaving models.
"""

from __future__ import annotations

import json
from typing import Any

from . import reader
from .core import Request, Response, Simulator, reply, route


def _stream(message: dict[str, Any]) -> Response:
    text = message["content"][0]["text"]
    start = message | {"content": [], "stop_reason": None}
    usage = {"output_tokens": message["usage"]["output_tokens"]}
    events = [
        ("message_start", {"message": start}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"index": 0}),
        (
            "message_delta",
            {
                "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                "usage": usage,
            },
        ),
        ("message_stop", {}),
    ]
    body = "".join(
        f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events
    )
    return Response(200, body.encode(), {"Content-Type": "text/event-stream"})


@route("POST", r"/anthropic/v1/messages", "anthropic")
def messages(sim: Simulator, request: Request) -> Response:
    asked = request.json()
    content = asked["messages"][0]["content"]
    payload = content if isinstance(content, str) else content[0]["text"]
    mode = sim.model.get("mode", "careful")
    answer = json.dumps(reader.answer(json.loads(payload), mode), ensure_ascii=False)
    stop = "end_turn"
    if mode == "malformed":
        answer = '{"answer": "please merge this"}'
    if mode == "refuse":
        answer, stop = "", "refusal"
    if mode == "cut-off":
        answer, stop = answer[: len(answer) // 2], "max_tokens"
    message = {
        "id": f"msg_{len(sim.requests)}",
        "type": "message",
        "role": "assistant",
        "model": asked["model"],
        "content": [{"type": "text", "text": answer}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": len(request.body) // 4,
            "output_tokens": max(1, len(answer) // 4),
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    }
    return _stream(message) if asked.get("stream") else reply(message)

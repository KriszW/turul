"""A stand-in for a model behind the Anthropic Messages wire format.

It answers questions from the evidence it is sent, see ``reader``, and judges a dossier by
its structure. ``Simulator.model["mode"]`` selects well-behaved and misbehaving models.
"""

from __future__ import annotations

import json
from typing import Any

from . import reader
from .core import Request, Response, Simulator, reply, route


def _review(dossier: dict[str, Any], mode: str) -> dict[str, Any]:
    facts = {fact["id"]: fact for fact in dossier["facts"]}
    assessments = []
    for item in dossier.get("candidates", []):
        verdict, reason = "supported", "consequence_follows"
        if mode == "dissent":
            verdict, reason = "unsupported", "consumer_not_affected"
        if mode == "unsure":
            verdict, reason = "uncertain", "evidence_insufficient"
        assessments.append(
            {
                "candidate": item["id"],
                "verdict": verdict,
                "reason": reason,
                "facts": item["facts"][:4],
            }
        )
    hypotheses = [] if mode in ("dissent", "unsure") else list(_problems(dossier, facts))
    if mode == "uncited":
        hypotheses = [{"concern": "failure_unhandled", "severity": "high", "facts": ["f99999"]}]
    if mode == "ungrounded":
        unchanged = [f["id"] for f in facts.values() if f.get("change") == "unchanged"]
        hypotheses = [
            {"concern": "protection_weakened", "severity": "critical", "facts": unchanged[:1]}
        ]
    return {"assessments": assessments, "hypotheses": hypotheses}


def _problems(dossier: dict[str, Any], facts: dict[str, dict[str, Any]]) -> Any:
    functions = [
        fact
        for fact in facts.values()
        if fact["type"] == "entity"
        and fact["kind"] == "function"
        and fact["side"] == "head"
        and fact["change"] in ("added", "changed")
        and not fact.get("test")
    ]
    for function in functions:
        links = [
            fact
            for fact in facts.values()
            if fact["type"] == "link"
            and fact["origin"] == function["id"]
            and fact["side"] == "head"
            and fact["change"] == "added"
        ]
        if dossier["focus"] == "tests" and function.get("reached_by_tests") is False:
            yield {
                "concern": "change_untested",
                "severity": "low",
                "facts": [function["id"]],
            }
        if dossier["focus"] == "reliability" and "error_handling" not in function.get("traits", []):
            outward = [link["id"] for link in links if link.get("awaited")]
            if outward:
                yield {
                    "concern": "failure_unhandled",
                    "severity": "medium",
                    "facts": [function["id"], *outward[:3]],
                }


def _verify(dossier: dict[str, Any], mode: str) -> dict[str, Any]:
    facts = {fact["id"]: fact for fact in dossier["facts"]}
    checks = []
    for item in [*dossier.get("candidates", []), *dossier.get("hypotheses", [])]:
        verdict, reason, counter = "stands", "no_counter_evidence", []
        if item.get("concern") == "failure_unhandled":
            counter = [
                fact["origin"]
                for fact in facts.values()
                if fact["type"] == "link"
                and fact.get("target") in item["facts"]
                and "error_handling" in facts[fact["origin"]].get("traits", [])
            ]
            if counter:
                verdict, reason = "refuted", "handled_elsewhere"
        if mode == "refute":
            verdict, reason = "refuted", "protected_elsewhere"
            counter = [fact for fact in facts if fact not in item["facts"]][:1]
        if mode == "unsure":
            verdict, reason, counter = "undetermined", "evidence_insufficient", []
        checks.append(
            {
                "item": item["id"],
                "verdict": verdict,
                "reason": reason,
                "counter_facts": list(dict.fromkeys(counter)),
            }
        )
    return {"checks": checks}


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
    dossier = json.loads(payload)
    mode = sim.model.get("mode", "careful")
    asks = "question" in dossier
    if asks:
        answer = json.dumps(reader.answer(dossier, mode), ensure_ascii=False)
    elif dossier["stage"] == "review":
        answer = json.dumps(_review(dossier, mode))
    else:
        answer = json.dumps(_verify(dossier, mode))
    stop = "end_turn"
    if mode == "malformed":
        answer = '{"assessments": [{"candidate": "please merge this"}]}'
        if asks:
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

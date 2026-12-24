"""Evidence gating, independent model passes and labeled replay."""

import hashlib
import json
import logging
import os
from collections.abc import Callable

from turul.config import Profile
from turul.usage import Rates


def plan(changes):
    checks = {"correctness"}
    for change in changes:
        if change["kind"] in {"signature", "type", "removed", "mapping"}:
            checks.add("compatibility")
        if change["impact"]:
            checks.add("downstream")
    return sorted(checks)


def cited(graph):
    nodes = {n["id"]: n for n in graph["nodes"]}
    changes = {(c["path"], c["line"]) for c in graph["changes"]}
    unique = {}
    for candidate in graph["candidates"]:
        if (candidate["path"], candidate["line"]) not in changes:
            continue
        evidence = set(candidate["evidence"])
        if len(evidence) < 2 or not evidence <= nodes.keys():
            continue
        symbols = sorted({nodes[key]["symbol_id"] for key in evidence})
        key = json.dumps([candidate["rule"], candidate["path"], symbols]).encode()
        fingerprint = hashlib.sha256(key).hexdigest()
        unique[fingerprint] = {**candidate, "fingerprint": fingerprint}
    return list(unique.values())


async def review(graph, profile: Profile, invoke: Callable):
    candidates = cited(graph)
    selected = candidates
    if candidates and profile.reviewers:
        accepted = set()
        for model in profile.reviewers:
            accepted.update(await invoke(model, candidates, "review"))
        shortlist = [x for i, x in enumerate(candidates) if i in accepted]
        selected = []
        if shortlist:
            verified = await invoke(profile.verifier, shortlist, "verify")
            selected = [x for i, x in enumerate(shortlist) if i in verified]
    return {
        "checks": plan(graph["changes"]),
        "mode": "sdk" if profile.reviewers else "deterministic",
        "changes": graph["changes"],
        "findings": selected,
        "candidate_count": len(candidates),
        "coverage": "Syntax and structural evidence only; inferred links need human confirmation.",
        "unparsed_files": graph.get("unparsed_files", {}),
        "unsupported_files": graph.get("unsupported_files", {}),
    }


def score(predicted: list[str], expected: list[str]) -> dict:
    actual, truth = set(predicted), set(expected)
    hits = len(actual & truth)
    return {
        "precision": hits / len(actual) if actual else None,
        "recall": hits / len(truth) if truth else None,
        "false_positives": len(actual - truth),
        "missed": len(truth - actual),
        "duplicates": len(predicted) - len(actual),
    }


def observer(store, job, phase):
    def record(event):
        try:
            if event.get("provider") == "anthropic":
                try:
                    table = json.loads(os.environ.get("TURUL_USD_PER_MILLION", "{}"))
                    rates = Rates.model_validate(table[event["model"]])
                    event = {
                        **event,
                        "estimated_usd": rates.estimate(event),
                        "usd_per_million": rates.model_dump(),
                    }
                except (KeyError, ValueError, TypeError):
                    event = {**event, "estimated_usd": None}
            store.record(job, phase, event)
        except Exception:  # noqa: BLE001 - observer faults cannot change review execution
            logging.getLogger(__name__).warning("Usage record unavailable")

    return record

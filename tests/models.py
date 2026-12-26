"""Model adapters and gateways connected to the simulator in memory."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import httpx2

from lab.simulator import Request, Simulator
from turul.inference import Gateway, Ledger
from turul.inference.claude import ClaudeAdapter
from turul.inference.copilot import CopilotAdapter
from turul.privacy import Payload, Shield
from turul.settings import Settings
from turul.workspace import ModelFile, Pricing

ENDPOINT = "http://127.0.0.1:9100/anthropic"
KEY = "sim-operator-anthropic-token"
PRICES = Pricing(input=3, output=15, cache_read=0.3, cache_write=3.75)


def settings(**values) -> Settings:
    return Settings(
        postgres="postgresql://unused",
        mongo="mongodb://unused",
        context=Path("context"),
        grants=Path("grants.yaml"),
        **values,
    )


def model(sdk: str = "anthropic", **values) -> ModelFile:
    return ModelFile(sdk=sdk, model="claude-sonnet-5", endpoint=ENDPOINT, **values)


def _handle(sim: Simulator, library):
    def send(request):
        headers = {name.lower(): value for name, value in request.headers.items()}
        answer = sim.handle(Request(request.method, str(request.url), headers, request.read()))
        return library.Response(answer.status, content=answer.body, headers=answer.headers)

    return library.MockTransport(send)


def claude(sim: Simulator, key: str = KEY, **values) -> ClaudeAdapter:
    return ClaudeAdapter(settings(), model(**values), key, _handle(sim, httpx2))


def copilot(sim: Simulator, key: str = KEY, **values) -> CopilotAdapter:
    return CopilotAdapter(settings(), model("copilot", **values), key, _handle(sim, httpx))


def told() -> Payload:
    """A small question with evidence, which the simulated model answers with a quotation."""
    shield = Shield(names=["docs"])
    evidence = {
        "id": "e1",
        "step": 1,
        "kind": shield.clear("document"),
        "source": "docs",
        "title": shield.clear("How the ledger works"),
        "place": shield.clear("docs/ledger.md"),
        "text": shield.clear("The ledger keeps its journal in one table."),
    }
    question = shield.clear("Where does the ledger keep its journal?")
    return shield.seal({"question": question, "steps_left": 7, "evidence": [evidence]})


class Recorder:
    """Stands in for the usage tables."""

    def __init__(self):
        self.calls = {}

    def start_call(self, call, owner, question, phase, sdk, name):
        self.calls[call] = {"phase": phase, "sdk": sdk, "model": name, "status": "started"}

    def finish_call(self, call, status, usage):
        self.calls[call] |= {"status": status, **usage}

    @property
    def rows(self):
        return list(self.calls.values())


def gateway(adapters, database=None, permit=lambda: None, sleep=lambda seconds: None):
    models = {name: model(pricing=PRICES) for name in adapters}
    ledger = Ledger(database, "owner", uuid4(), models)
    return Gateway(adapters, ledger, permit, sleep), ledger

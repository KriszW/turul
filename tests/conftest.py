from __future__ import annotations

import pytest

from lab.simulator import Simulator
from turul.contracts import AwsCredential, BasicCredential, BearerCredential
from turul.providers import provider_kinds
from turul.providers.sdk import ProviderEnv

BASE = "http://127.0.0.1:9100"


@pytest.fixture
def sim() -> Simulator:
    return Simulator(BASE)


class Connect:
    """Build providers against the simulator with a synthetic user's credential."""

    def __init__(self, sim: Simulator):
        self.sim = sim

    def __call__(self, kind: str, options: dict, user: str = "alice", **env):
        adapter = provider_kinds()[kind]
        service = {
            "azure-repos": "azure-devops",
            "azure-boards": "azure-devops",
            "azure-pipelines": "azure-devops",
            "helm": "kubernetes",
        }.get(kind, kind)
        token = f"sim-{user}-{service}-token"
        if "credential" not in env:
            if not adapter.accepts:
                env["credential"] = None
            elif adapter.accepts == ("aws",):
                env["credential"] = AwsCredential(
                    access_key_id=token,
                    secret_access_key="simulated-aws-secret",
                    session_token="session",
                )
            else:
                env["credential"] = BearerCredential(token=token)
        env.setdefault("client", self.sim.client())
        env.setdefault("sleep", lambda seconds: None)
        return adapter("item", adapter.options_model.model_validate(options), ProviderEnv(**env))


@pytest.fixture
def connect(sim) -> Connect:
    return Connect(sim)


def basic(user: str, password: str) -> BasicCredential:
    return BasicCredential(username=user, password=password)

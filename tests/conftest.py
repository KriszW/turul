from __future__ import annotations

import os
from uuid import uuid4

import psycopg
import pytest

from lab.simulator import Simulator
from lab.simulator.imap import dial
from lab.world import BASE
from turul.contracts import AwsCredential, BasicCredential, BearerCredential
from turul.providers import provider_kinds
from turul.providers.sdk import ProviderEnv

POSTGRES = os.environ.get("TURUL_TEST_POSTGRES")
MONGO = os.environ.get("TURUL_TEST_MONGO")
_MISSING = not (POSTGRES and MONGO)


needs_databases = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _MISSING, reason="set TURUL_TEST_POSTGRES and TURUL_TEST_MONGO to disposable databases"
    ),
]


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
            elif adapter.accepts == ("basic",):
                env["credential"] = basic(user, token)
            else:
                env["credential"] = BearerCredential(token=token)
        env.setdefault("client", self.sim.client())
        env.setdefault("connect", dial(self.sim))
        env.setdefault("sleep", lambda seconds: None)
        return adapter("item", adapter.options_model.model_validate(options), ProviderEnv(**env))


@pytest.fixture
def connect(sim) -> Connect:
    return Connect(sim)


def basic(user: str, password: str) -> BasicCredential:
    return BasicCredential(username=user, password=password)


@pytest.fixture
def empty_postgres():
    """A database created for one test and dropped afterwards."""
    name = f"turul_test_{uuid4().hex[:12]}"
    with psycopg.connect(POSTGRES, autocommit=True) as connection:
        connection.execute(f'create database "{name}"')
    parts = psycopg.conninfo.conninfo_to_dict(POSTGRES) | {"dbname": name}
    yield psycopg.conninfo.make_conninfo(**parts)
    with psycopg.connect(POSTGRES, autocommit=True) as connection:
        connection.execute(f'drop database "{name}" with (force)')


@pytest.fixture
def postgres(empty_postgres):
    from turul.storage import migrate

    migrate(empty_postgres)
    return empty_postgres


@pytest.fixture
def database(postgres):
    from turul.storage import Database

    found = Database(postgres).open()
    yield found
    found.close()


@pytest.fixture
def mongo():
    from pymongo import MongoClient

    name = f"turul_test_{uuid4().hex[:12]}"
    yield f"{MONGO.rstrip('/')}/{name}"
    with MongoClient(MONGO) as client:
        client.drop_database(name)


@pytest.fixture
def artifacts(mongo):
    from turul.storage import Artifacts

    found = Artifacts(mongo)
    found.migrate()
    yield found
    found.close()

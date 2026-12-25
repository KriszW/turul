"""The lab context, its people and their linked accounts, connected in memory."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from lab.simulator import Simulator
from lab.simulator.repositories import Repository
from tests.conftest import BASE
from tests.models import KEY, claude
from turul.access import Gate
from turul.accounts import Accounts
from turul.contracts import AwsCredential, BearerCredential, ReviewRequest
from turul.identity import Grants, Principal
from turul.providers.sdk import ProviderEnv
from turul.vault import Vault
from turul.worker import Worker
from turul.workspace import Context, load_context

LAB = Path(__file__).parent.parent / "lab" / "context"
SERVICES = {
    "azure-repos": "azure-devops",
    "azure-boards": "azure-devops",
    "azure-pipelines": "azure-devops",
    "helm": "kubernetes",
}


class Shelf:
    """Linked accounts in memory, for tests that are not about the database."""

    def __init__(self):
        self.rows = {}

    def put_account(self, owner, name, sealed, expires, renewable):
        self.rows[(owner, name)] = {
            "sealed": sealed,
            "expires_at": expires,
            "renewable": renewable,
        }

    def account(self, owner, name):
        return self.rows.get((owner, name))

    def drop_account(self, owner, name):
        return self.rows.pop((owner, name), None) is not None


def copy_context(target: Path) -> Path:
    shutil.copytree(LAB, target)
    for path in target.rglob("*.yaml"):
        path.write_text(path.read_text("utf-8").replace("https://localhost:9443", BASE), "utf-8")
    return target


class World:
    def __init__(self, sim: Simulator, folder: Path, database=None):
        self.sim = sim
        self.folder = copy_context(folder / "context")
        self.grants_file = folder / "grants.yaml"
        self.context = self.load()
        self.grant("alice")
        self.grants = Grants(self.grants_file)
        self.accounts = Accounts(
            database or Shelf(), Vault([b"k" * 32]), lambda url: url, client=sim.client()
        )
        self.env = ProviderEnv(client=sim.client(), sleep=lambda seconds: None)
        self.time = 0.0
        self.gate = self.new_gate()

    def new_gate(self) -> Gate:
        return Gate(self.grants, self.accounts, self.env, lambda: self.time)

    def load(self) -> Context:
        return load_context(self.folder, lambda url: url, production=True)

    def grant(self, *subjects: str, without: tuple[str, ...] = (), profiles=None) -> None:
        names = [name for name in self.context.providers if name not in without]
        every = list(self.context.profiles) if profiles is None else profiles
        grants = [{"subject": s, "profiles": every, "providers": names} for s in subjects]
        self.grants_file.write_text(yaml.safe_dump({"version": 1, "grants": grants}), "utf-8")

    @staticmethod
    def person(name: str = "alice") -> Principal:
        return Principal(issuer=f"{BASE}/oidc", audience="turul", subject=name, method="oidc")

    def link(self, person: str = "alice", without: tuple[str, ...] = ()) -> Principal:
        """Link every account the way a person would, using their own tokens."""
        principal = self.person(person)
        for name, definition in self.context.providers.items():
            if name in without or not definition.adapter.accepts:
                continue
            token = f"sim-{person}-{SERVICES.get(definition.kind, definition.kind)}-token"
            value = BearerCredential(token=token)
            if definition.adapter.accepts == ("aws",):
                value = AwsCredential(
                    access_key_id=token,
                    secret_access_key="simulated-aws-secret",
                    session_token="session",
                )
            self.accounts.link(principal, self.context, name, value)
        return principal

    def bindings(self, *names: str) -> dict[str, str]:
        return {name: self.context.binding(name) for name in names}

    def repository(self, name: str) -> Repository:
        return self.sim.shop[name]

    def commit(self, name: str, files: dict[str, bytes], change: int | None = None) -> str:
        """Push files to the main branch, or to the branch of a numbered change."""
        found = self.repository(name)
        branch = f"change/{change}" if change else "main"
        parent = found.branches[branch]
        revision = found.commit(found.commits[parent] | files, f"Update {branch}", parent)
        found.branches[branch] = revision
        if change:
            found.changes[change].head = revision
        return revision

    def edit(self, path: str, old: str, new: str) -> None:
        """Change a context file and load the workspace again."""
        file = self.folder / path
        text = file.read_text("utf-8")
        assert old in text
        file.write_text(text.replace(old, new), "utf-8")
        self.context = self.load()


class Lab:
    """One worker and everything around it. ``hook`` runs before each model request."""

    def __init__(self, sim, folder, database, artifacts):
        self.world = World(sim, folder, database)
        self.sim, self.database, self.artifacts = sim, database, artifacts
        self.alice = self.world.link("alice")
        self.hook = lambda: None
        self.keys = []
        self.worker = self.new_worker()

    def new_worker(self, **options):
        world = self.world
        return Worker(
            world.context,
            self.database,
            self.artifacts,
            world.gate,
            world.accounts,
            self._open,
            **options,
        )

    def _open(self, name, model, credential):
        key = credential.token.get_secret_value() if credential else KEY
        self.keys.append((name, key))
        adapter = claude(self.sim, key)
        ask = adapter.complete

        def complete(*arguments):
            self.hook()
            return ask(*arguments)

        adapter.complete = complete
        return adapter

    def submit(self, profile="backend", change=101, person=None, **values):
        person = person or self.alice
        body = {"profile": profile, "selection": {"change": change}, **values}
        return self.database.submit(
            person.owner,
            person.model_dump(mode="json"),
            ReviewRequest.model_validate(body),
            "",
            self.world.context.revision,
        )

    def review(self, *arguments, **values):
        review = self.submit(*arguments, **values)
        assert self.worker.run_once()
        return self.get(review)

    def get(self, review):
        return self.database.get(self.alice.owner, review)

    def model_requests(self):
        return [r for r in self.sim.requests if r.path.startswith("/anthropic")]

    def stored(self):
        """How many artifacts of any kind exist, published or not."""
        return sum(
            self.artifacts._db[name].count_documents({})
            for name in ("manifests", "nodes", "edges", "changes", "evidence")
        )

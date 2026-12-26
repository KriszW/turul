"""The lab context, its people and their linked accounts, connected in memory.

Tests and measurements use this. ``python -m lab up`` starts real processes instead.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from turul.access import Gate
from turul.accounts import Accounts
from turul.contracts import AwsCredential, BasicCredential, BearerCredential
from turul.identity import Grants, Principal
from turul.providers.sdk import ProviderEnv
from turul.vault import Vault
from turul.workspace import Context, load_context

from .simulator import Simulator
from .simulator.imap import dial
from .simulator.oidc import SECRET
from .simulator.repositories import Repository

CONTEXT = Path(__file__).with_name("context")
BASE = "http://127.0.0.1:9100"
SERVICES = {
    "azure-repos": "azure-devops",
    "azure-boards": "azure-devops",
    "azure-pipelines": "azure-devops",
    "helm": "kubernetes",
}


class Shelf:
    """Linked accounts in memory, for work that is not about the database."""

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
    shutil.copytree(CONTEXT, target)
    for path in target.rglob("*.yaml"):
        path.write_text(path.read_text("utf-8").replace("https://localhost:9443", BASE), "utf-8")
    return target


def sign_in_secrets(context: Context) -> dict[str, str]:
    """What an operator would have put into files for the providers of this context."""
    return {
        name: SECRET
        for name, definition in context.providers.items()
        if definition.sign_in and definition.sign_in.needs_secret
    }


class World:
    def __init__(self, sim: Simulator, folder: Path, database=None):
        self.sim = sim
        self.folder = copy_context(folder / "context")
        self.grants_file = folder / "grants.yaml"
        self.context = self.load()
        self.grant("alice")
        self.grants = Grants(self.grants_file)
        self.accounts = Accounts(
            database or Shelf(),
            Vault([b"k" * 32]),
            lambda url: url,
            client=sim.client(),
            secrets=sign_in_secrets(self.context),
        )
        self.env = ProviderEnv(client=sim.client(), connect=dial(sim), sleep=lambda seconds: None)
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
            elif definition.adapter.accepts == ("basic",):
                value = BasicCredential(username=person, password=token)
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

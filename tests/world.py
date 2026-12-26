"""One worker over the lab context, with everything it needs in memory."""

from __future__ import annotations

from datetime import timedelta

from lab.world import SERVICES, Shelf, World, copy_context
from tests.models import KEY, claude
from turul.contracts import QuestionRequest, ReviewRequest
from turul.storage.artifacts import KINDS
from turul.worker import Worker

# Long enough for a busy machine. It is renewed three times as often.
LEASE = 3.0

__all__ = ["LEASE", "SERVICES", "Lab", "Shelf", "World", "copy_context"]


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

    def quick_worker(self):
        """A worker whose lease a test can wait for."""
        return self.new_worker(lease=timedelta(seconds=LEASE))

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

    def submit_question(self, question, profile="company", person=None, **values):
        person = person or self.alice
        follows = values.get("follows")
        earlier = self.database.question(person.owner, follows) if follows else None
        return self.database.submit(
            person.owner,
            person.model_dump(mode="json"),
            QuestionRequest(profile=profile, question=question, **values),
            question,
            self.world.context.revision,
            conversation=earlier.conversation if earlier else None,
        )

    def ask(self, question, profile="company", person=None, **values):
        person = person or self.alice
        found = self.submit_question(question, profile, person, **values)
        assert self.worker.run_once()
        return self.database.question(person.owner, found)

    def kept(self, question, kind, person=None):
        """What is stored with an answer."""
        owner = (person or self.alice).owner
        artifact = self.database.artifact(owner, question, "question")
        return self.artifacts.read(owner, artifact, kind)[0]

    def model_requests(self):
        return [r for r in self.sim.requests if r.path.startswith("/anthropic")]

    def stored(self):
        """How many artifacts of any kind exist, published or not."""
        return sum(self.artifacts._db[name].count_documents({}) for name in ("manifests", *KINDS))

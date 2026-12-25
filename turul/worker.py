"""Runs queued reviews, one at a time, with the access of the person who asked."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

from .access import Gate
from .accounts import Accounts
from .contracts import Credential, ReviewState
from .errors import Conflict, TurulError
from .identity import Principal
from .inference import Gateway, Ledger, ModelAdapter
from .logs import failure
from .review.collect import Collector, Contents
from .review.engine import Engine
from .review.record import artifacts, result
from .storage import Artifacts, Claim, Database, Files
from .workspace import Context, ModelFile

log = logging.getLogger("turul.worker")
HEARTBEAT = 15.0
# How long the index keeps a file that nobody's listing contained.
UNUSED = timedelta(days=30)
UNEXPECTED = "Something unexpected went wrong. The server log has the details."

OpenModel = Callable[[str, ModelFile, Credential | None], ModelAdapter]


class Stopped(Exception):
    """The job was cancelled, taken over, or the worker is shutting down."""


class Lease:
    """Keeps a job ours in the background and notices when it no longer is."""

    def __init__(
        self, database: Database, claim: Claim, length: timedelta, stopping: threading.Event
    ):
        self._database = database
        self._claim = claim
        self._length = length
        self._stopping = stopping
        self._until = time.monotonic() + length.total_seconds()
        self._lost = threading.Event()
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._keep, name="turul-lease", daemon=True)

    def __enter__(self) -> Lease:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()
        self._thread.join()

    def _keep(self) -> None:
        length = self._length.total_seconds()
        # Often enough that cancelling a review is noticed quickly.
        while not self._done.wait(min(length / 3, 2.0)):
            asked = time.monotonic()
            try:
                if not self._database.renew(self._claim, self._length):
                    self._lost.set()
                    return
                self._until = asked + length
            except Exception as error:
                log.warning("a lease was not renewed", extra=failure(error))

    def check(self) -> None:
        late = time.monotonic() > self._until
        if late or self._lost.is_set() or self._stopping.is_set():
            raise Stopped


class Worker:
    def __init__(
        self,
        context: Context,
        database: Database,
        store: Artifacts,
        gate: Gate,
        accounts: Accounts,
        open_model: OpenModel,
        lease: timedelta = timedelta(minutes=15),
        name: str | None = None,
    ):
        self._context = context
        self._database = database
        self._store = store
        self._gate = gate
        self._accounts = accounts
        self._open_model = open_model
        self._lease = lease
        self._contents = Contents()
        self.name = name or f"worker-{uuid4().hex[:12]}"
        self.stopping = threading.Event()

    # --- one review ---------------------------------------------------------------------

    def run_once(self) -> bool:
        """Run the next queued review. False means there was none."""
        claim = self._database.claim(self._lease)
        if claim is None:
            return False
        started = time.monotonic()
        state, code = "failed", ""
        try:
            with Lease(self._database, claim, self._lease, self.stopping) as lease:
                self._review(claim, lease)
            state = "completed"
        except Stopped:
            state = self._settle(claim)
        except TurulError as error:
            code = error.code
            self._fail(claim, error.message)
        except Exception as error:
            log.error("a review failed unexpectedly", extra={"review": claim.id, **failure(error)})
            code = "internal"
            self._fail(claim, UNEXPECTED)
        log.info(
            "review finished",
            extra={
                "review": claim.id,
                "state": state,
                "code": code,
                "seconds": round(time.monotonic() - started, 1),
            },
        )
        return True

    def _fail(self, claim: Claim, message: str) -> None:
        self._database.finish(claim, ReviewState.failed, failure=message)

    def _settle(self, claim: Claim) -> str:
        """Cancelled by a person, handed back at shutdown, or already somebody else's."""
        if self._database.finish(claim, ReviewState.cancelled):
            return "cancelled"
        if self.stopping.is_set():
            self._database.release(claim)
        return "released"

    def _review(self, claim: Claim, lease: Lease) -> None:
        context, request = self._context, claim.request
        principal = Principal.model_validate(claim.identity)
        if principal.owner != claim.owner:
            raise Conflict("this review does not belong to the person it names")
        if claim.workspace_revision != context.revision:
            raise Conflict("The context changed after this review was submitted. Submit it again.")
        profile = request.profile
        self._gate.authorize(principal, context, profile)
        models = {
            name: self._open_model(name, context.models[name], self._model_account(claim, name))
            for name in context.profile_models(profile)
        }

        session = self._gate.session(claim.owner, context)
        material = Collector(session, context, claim.owner, self._contents, lease.check).collect(
            request
        )
        contributors = material.contributors
        self._database.pin(claim, material.pins, material.title, contributors)

        def permit() -> None:
            lease.check()
            self._gate.allow(principal, context, profile, contributors)
            if not self._database.mark_inference(claim):
                raise Stopped

        ledger = Ledger(self._database, claim.owner, claim.id, context.models)
        chosen = context.profiles[profile]
        engine = Engine(
            Gateway(models, ledger, permit) if models else None, chosen.reviewers, chosen.verifier
        )
        outcome = engine.review(material.comparison, material.facts)
        lease.check()
        self._store.write(claim.owner, claim.token, artifacts(outcome, material))
        published = False
        try:
            # The last word before anything becomes visible.
            self._gate.allow(principal, context, profile, contributors)
            report = result(outcome, material, request, models, ledger.complete)
            published = self._database.finish(claim, ReviewState.completed, report)
        finally:
            if not published:
                self._store.discard(claim.owner, claim.token)
        if not published:
            raise Stopped

    def _model_account(self, claim: Claim, name: str) -> Credential | None:
        if self._context.models[name].credential == "operator":
            return None
        return self._accounts.open(claim.owner, name)

    # --- the process --------------------------------------------------------------------

    def run(self, idle: float = 1.0) -> None:
        """Work until ``stopping`` is set. Outages are waited out, not fatal."""
        beat = threading.Thread(target=self._beat, name="turul-heartbeat", daemon=True)
        beat.start()
        purged = 0.0
        while not self.stopping.is_set():
            try:
                if time.monotonic() - purged > 3600 or not purged:
                    self._database.purge()
                    Files(self._database).purge(UNUSED)
                    purged = time.monotonic()
                busy = self.run_once()
            except Exception as error:
                log.warning("the queue cannot be read", extra=failure(error))
                busy = False
            if not busy:
                self.stopping.wait(idle)
        beat.join()

    def _beat(self) -> None:
        while True:
            try:
                self._database.heartbeat(self.name, self._context.revision)
            except Exception as error:
                log.warning("the heartbeat was not recorded", extra=failure(error))
            if self.stopping.wait(HEARTBEAT):
                return


__all__ = ["Lease", "Stopped", "Worker"]

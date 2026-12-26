"""Runs queued questions and reviews with the access of the person who asked."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta
from uuid import uuid4

from .access import Gate
from .accounts import Accounts
from .ask import record
from .ask.desk import Desk
from .ask.engine import Engine as Asking
from .ask.recall import Turn, purpose, said
from .contracts import (
    Answer,
    Credential,
    QuestionRequest,
    ReviewRequest,
    ReviewResult,
    ReviewState,
)
from .errors import Conflict, Denied, Expired, Invalid, NotFound, TurulError
from .identity import Principal
from .inference import Gateway, Ledger, ModelAdapter
from .logs import failure
from .privacy import Shield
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
# How many earlier answers a question can refer to, and how far back they are looked for.
TURNS = 3
BACK = 10
FORGOTTEN = "Earlier parts of this conversation have expired, so the model was not told of them."
HIDDEN = (
    "An earlier answer of this conversation was not used, because your access to what it rests on"
    " could not be confirmed."
)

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
        # Often enough that cancelling a job is noticed quickly.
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
        jobs: int = 1,
    ):
        """``jobs`` is how many run at the same time in this process."""
        self._context = context
        self._database = database
        self._store = store
        self._gate = gate
        self._accounts = accounts
        self._open_model = open_model
        self._lease = lease
        self._jobs = jobs
        self._contents = Contents()
        self.name = name or f"worker-{uuid4().hex[:12]}"
        self.stopping = threading.Event()

    # --- one job ------------------------------------------------------------------------

    def run_once(self) -> bool:
        """Run the next queued job. False means there was none."""
        claim = self._database.claim(self._lease)
        if claim is None:
            return False
        started = time.monotonic()
        state, code = "failed", ""
        try:
            with Lease(self._database, claim, self._lease, self.stopping) as lease:
                work = self._question if claim.kind == "question" else self._review
                work(claim, lease)
            state = "completed"
        except Stopped:
            state = self._settle(claim)
        except TurulError as error:
            code = error.code
            self._fail(claim, error.message)
        except Exception as error:
            log.error("a job failed unexpectedly", extra={"job": claim.id, **failure(error)})
            code = "internal"
            self._fail(claim, UNEXPECTED)
        log.info(
            f"{claim.kind} finished",
            extra={
                "job": claim.id,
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

    # --- what both kinds of jobs need ---------------------------------------------------

    def _asker(self, claim: Claim) -> Principal:
        """The person who submitted this job, if it can still run as they meant it."""
        principal = Principal.model_validate(claim.identity)
        if principal.owner != claim.owner:
            raise Conflict(f"this {claim.kind} does not belong to the person it names")
        if claim.workspace_revision != self._context.revision:
            raise Conflict(
                f"The context changed after this {claim.kind} was submitted. Submit it again."
            )
        self._gate.authorize(principal, self._context, claim.request.profile)
        return principal

    @contextmanager
    def _models(self, claim: Claim, names: Iterable[str]) -> Iterator[dict[str, ModelAdapter]]:
        opened: dict[str, ModelAdapter] = {}
        try:
            for name in names:
                credential = self._model_account(claim, name)
                opened[name] = self._open_model(name, self._context.models[name], credential)
            yield opened
        finally:
            for adapter in opened.values():
                with suppress(Exception):
                    adapter.close()

    def _model_account(self, claim: Claim, name: str) -> Credential | None:
        if self._context.models[name].credential == "operator":
            return None
        return self._accounts.open(claim.owner, name)

    def _permit(self, claim: Claim, lease: Lease, allow: Callable[[], None]) -> Callable[[], None]:
        """Runs before every request to a model."""

        def permit() -> None:
            lease.check()
            allow()
            if not self._database.mark_inference(claim):
                raise Stopped

        return permit

    def _publish(
        self,
        claim: Claim,
        items: dict[str, list[dict]],
        allow: Callable[[], None],
        result: Callable[[], ReviewResult | Answer],
    ) -> None:
        self._store.write(claim.owner, claim.token, items)
        published = False
        try:
            # The last word before anything becomes visible.
            allow()
            published = self._database.finish(claim, ReviewState.completed, result())
        finally:
            if not published:
                self._store.discard(claim.owner, claim.token)
        if not published:
            raise Stopped

    # --- one question -------------------------------------------------------------------

    def _question(self, claim: Claim, lease: Lease) -> None:
        context, request = self._context, claim.request
        assert isinstance(request, QuestionRequest)
        principal = self._asker(claim)
        profile = request.profile
        name = context.profiles[profile].model
        if name is None:
            raise Invalid("this profile has no model that answers questions")
        turns, contributors, gaps = self._earlier(claim, principal)
        assert claim.conversation
        keys = self._accounts.derive(purpose(claim.owner, claim.conversation))

        def report(progress: str, sources: set[str]) -> None:
            contributors.update({source: context.binding(source) for source in sources})
            self._database.report(claim, progress, contributors)

        def allow() -> None:
            self._gate.allow(principal, context, profile, contributors)

        ledger = Ledger(self._database, claim.owner, claim.id, context.models)
        model = context.models[name]
        with self._models(claim, [name]) as models:
            desk = Desk(
                self._gate.session(claim.owner, context),
                context,
                profile,
                Files(self._database),
                for_models=True,
                alive=lease.check,
            )
            gateway = Gateway(models, ledger, self._permit(claim, lease, allow))
            shield = Shield(names=context.names)
            engine = Asking(desk, gateway, name, shield, model.max_input_characters, report)
            outcome = engine.answer(request.question, request.lookups, turns, keys, gaps)
        lease.check()
        answer = outcome.answer(model.model, ledger.complete)
        described = {source: context.binding(source) for source in outcome.described}
        marks = shield.marks(keys[0], said(answer))
        kept = record.artifacts(outcome, described, marks)
        self._publish(claim, kept, allow, lambda: answer)

    def _earlier(
        self, claim: Claim, principal: Principal
    ) -> tuple[list[Turn], dict[str, str], list[str]]:
        """The answers this question follows, the oldest first, and what they were derived from.

        Whatever the person can no longer see all of is left out, and so is what this profile
        does not give to a model.
        """
        context, request = self._context, claim.request
        assert isinstance(request, QuestionRequest)
        allowed = {
            name
            for name in context.profile_providers(request.profile)
            if context.providers[name].models
        }
        turns: list[Turn] = []
        contributors: dict[str, str] = {}
        gaps: dict[str, None] = {}
        follows = request.follows
        for _ in range(BACK):
            if follows is None or len(turns) == TURNS:
                break
            try:
                earlier = self._database.question(claim.owner, follows)
            except NotFound:
                gaps[FORGOTTEN] = None
                break
            follows = earlier.request.follows
            if earlier.answer is None or earlier.conversation != claim.conversation:
                continue
            sources = self._database.contributors(claim.owner, [earlier.id])[earlier.id]
            try:
                if not sources.keys() <= allowed:
                    raise Denied("this profile does not give all of it to a model")
                self._gate.allow(principal, context, earlier.profile, sources)
                turn = record.turn(self._database, self._store, claim.owner, earlier)
            except Expired:
                gaps[FORGOTTEN] = None
            except TurulError:
                gaps[HIDDEN] = None
            else:
                turns.insert(0, turn)
                contributors.update(sources)
        return turns, contributors, [*gaps]

    # --- one review ---------------------------------------------------------------------

    def _review(self, claim: Claim, lease: Lease) -> None:
        context, request = self._context, claim.request
        assert isinstance(request, ReviewRequest)
        principal = self._asker(claim)
        profile = request.profile
        with self._models(claim, context.profile_models(profile)) as models:
            session = self._gate.session(claim.owner, context)
            material = Collector(
                session, context, claim.owner, self._contents, lease.check
            ).collect(request)
            contributors = material.contributors
            self._database.pin(claim, material.pins, material.title, contributors)

            def allow() -> None:
                self._gate.allow(principal, context, profile, contributors)

            ledger = Ledger(self._database, claim.owner, claim.id, context.models)
            chosen = context.profiles[profile]
            engine = Engine(
                Gateway(models, ledger, self._permit(claim, lease, allow)) if models else None,
                chosen.reviewers,
                chosen.verifier,
            )
            outcome = engine.review(material.comparison, material.facts)
            lease.check()
            self._publish(
                claim,
                artifacts(outcome, material),
                allow,
                lambda: result(outcome, material, request, models, ledger.complete),
            )

    # --- the process --------------------------------------------------------------------

    def run(self, idle: float = 1.0) -> None:
        """Work until ``stopping`` is set. Outages are waited out, not fatal."""
        beat = threading.Thread(target=self._beat, name="turul-heartbeat", daemon=True)
        beat.start()
        others = [
            threading.Thread(target=self._take, args=(idle,), name=f"turul-job-{number}")
            for number in range(2, self._jobs + 1)
        ]
        for other in others:
            other.start()
        self._take(idle, purging=True)
        for thread in (*others, beat):
            thread.join()

    def _take(self, idle: float, purging: bool = False) -> None:
        """One job after another."""
        purged = 0.0
        while not self.stopping.is_set():
            try:
                if purging and (time.monotonic() - purged > 3600 or not purged):
                    self._database.purge()
                    Files(self._database).purge(UNUSED)
                    purged = time.monotonic()
                busy = self.run_once()
            except Exception as error:
                log.warning("the queue cannot be read", extra=failure(error))
                busy = False
            if not busy:
                self.stopping.wait(idle)

    def _beat(self) -> None:
        while True:
            try:
                self._database.heartbeat(self.name, self._context.revision)
            except Exception as error:
                log.warning("the heartbeat was not recorded", extra=failure(error))
            if self.stopping.wait(HEARTBEAT):
                return


__all__ = ["Lease", "Stopped", "Worker"]

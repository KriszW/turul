"""What coding agents are given: evidence for a task, and answers to their lookups.

Everything an agent reads goes to its model, so it passes the same tokenizer as a question.
What tokens and ids stand for is only in the memory of the server, for as long as the agent
works. No agent ever learns it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import UUID

from ..contracts import (
    AgentLookup,
    ContextRequest,
    Handed,
    Source,
    SourceReport,
    SourceTable,
)
from ..errors import Invalid
from ..privacy import Shield
from .desk import Desk
from .desks import Desks
from .evidence import Clearing, Evidence, citation, told
from .pack import Pack

# Seconds after which a session that is not used ends.
IDLE = 2 * 3600.0
# How many sessions one person can have, and all of them together.
EACH = 20
ALL = 500
# Characters of evidence that one session remembers.
KEPT = 5_000_000


@dataclass
class _Session:
    shield: Shield
    used: float
    lock: threading.Lock = field(default_factory=threading.Lock)
    steps: int = 0
    fresh: bool = True

    def __post_init__(self) -> None:
        self.clear = Clearing(self.shield)
        self.evidence = Evidence(self.shield, self.clear)

    def step(self) -> int:
        self.steps += 1
        return self.steps

    def hand(
        self,
        ids: Sequence[str],
        gaps: Iterable[str],
        sources: Iterable[str],
        most: int,
        more: bool = False,
    ) -> Handed:
        gaps, sources = [*gaps], [*sources]
        seen, problems = self.clear.settle(
            lambda: (self.evidence.best(most, ids), self.problems(gaps, sources))
        )
        self.evidence.keep(KEPT)
        fresh, self.fresh = self.fresh, False
        return Handed(
            evidence=[told(view) for view in seen.full.values()],
            left_out=[citation(told(view)) for view in seen.views if view["id"] not in seen.full],
            omitted=len(ids) - len(seen.views),
            gaps=problems,
            more=more,
            fresh=fresh,
        )

    def problems(self, gaps: Iterable[str], sources: Sequence[str]) -> list[str]:
        found = [self.clear.problem(gap, sources) for gap in gaps]
        return [f"{name}: {problem.text}" if name else problem.text for name, problem in found]


class Agents:
    def __init__(
        self,
        desks: Desks,
        names: Sequence[str],
        providers: Iterable[str],
        clock: Callable[[], float] = time.monotonic,
    ):
        """``names`` are always personal data. ``providers`` are the names of all systems."""
        self._desks = desks
        self._names = names
        self._providers = [*providers]
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[tuple[str, str, UUID], _Session] = {}

    def context(self, owner: str, request: ContextRequest) -> Handed:
        """What somebody has to know before they start this task."""

        def work(desk: Desk) -> Handed:
            session = self._session(owner, request.profile, request.session)
            with session.lock:
                pack = Pack(desk, session.evidence, session.step())
                ids, gaps = pack.prepare(session.shield.resolve(request.task))
                return session.hand(ids, gaps, self._providers, request.most)

        return self._run(owner, request, work)

    def look(self, owner: str, request: AgentLookup) -> Handed:
        def work(desk: Desk) -> Handed:
            session = self._session(owner, request.profile, request.session)
            with session.lock:
                step = session.step()
                try:
                    order = session.evidence.order(request.lookup)
                except Invalid as error:
                    return session.hand([], [error.message], self._providers, request.most)
            found = desk.alone(order, request.pending)
            with session.lock:
                [ids] = session.evidence.add([found], step)
                return session.hand(ids, found.gaps, self._providers, request.most, found.cut)

        return self._run(owner, request, work)

    def sources(self, owner: str, profile: str, name: UUID) -> SourceReport:
        """What can be looked up. People wrote the descriptions, so they are cleared as well."""

        def work(desk: Desk) -> SourceReport:
            session = self._session(owner, profile, name)
            report = desk.report()
            text, code = session.clear.text, session.clear.code

            def table(item: SourceTable) -> SourceTable:
                return SourceTable(
                    name=code(item.name).text,
                    title=text(item.title).text,
                    fields=[code(field).text for field in item.fields],
                    timed=item.timed,
                )

            def source(item: Source) -> Source:
                changes = {
                    "description": text(item.description).text,
                    "tables": [table(each) for each in item.tables],
                }
                return item.model_copy(update=changes)

            with session.lock:
                return session.clear.settle(
                    lambda: SourceReport(
                        sources=[source(item) for item in report.sources],
                        gaps=session.problems(report.gaps, self._providers),
                    )
                )

        return self._desks.run(owner, profile, ("agent sources", name), work, for_models=True)

    def forget(self, owner: str) -> None:
        """End the sessions of a person who changed their accounts."""
        with self._lock:
            self._sessions = {
                key: session for key, session in self._sessions.items() if key[0] != owner
            }

    def _run(
        self, owner: str, request: ContextRequest | AgentLookup, work: Callable[[Desk], Handed]
    ) -> Handed:
        key = type(request).__name__, sha256(request.model_dump_json().encode()).digest()
        return self._desks.run(owner, request.profile, key, work, for_models=True)

    def _session(self, owner: str, profile: str, name: UUID) -> _Session:
        key = owner, profile, name
        with self._lock:
            now = self._clock()
            found = self._sessions.pop(key, None)
            self._sessions = {
                other: session
                for other, session in self._sessions.items()
                if session.used > now - IDLE
            }
            if found is None or found.used <= now - IDLE:
                found = _Session(Shield(names=self._names), now)
                own = [other for other in self._sessions if other[0] == owner]
                for other in own[: max(0, len(own) - EACH + 1)]:
                    del self._sessions[other]
                for other in [*self._sessions][: max(0, len(self._sessions) - ALL + 1)]:
                    del self._sessions[other]
            found.used = now
            # The one that was used last is always at the end.
            self._sessions[key] = found
            return found


__all__ = ["Agents"]

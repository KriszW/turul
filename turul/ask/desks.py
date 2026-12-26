"""Desks of people who look things up themselves, kept for a minute.

Opening one lists every repository of a profile, and the first time it also reads them. That
can take longer than anybody waits for an answer, so it goes on when a request gives up.
"""

from __future__ import annotations

import math
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial

from ..access import Gate
from ..errors import Conflict, Unavailable
from ..storage import Files
from ..workspace import Context
from .desk import Desk

# Seconds a desk is used after it was opened, and seconds one request waits.
KEPT = 60.0
PATIENCE = 25.0
DESKS = 50
THREADS = 16
# How many lookups run at the same time, for one person and for all.
EACH = 6
ALL = 24


@dataclass
class _Kept:
    opening: Future[Desk]
    until: float = math.inf


class Desks:
    def __init__(
        self,
        gate: Gate,
        context: Context,
        files: Files,
        *,
        patience: float = PATIENCE,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._gate = gate
        self._context = context
        self._files = files
        self._patience = patience
        self._clock = clock
        self._pool = ThreadPoolExecutor(THREADS, thread_name_prefix="turul-desk")
        self._lock = threading.RLock()
        self._kept: dict[tuple[str, str], _Kept] = {}
        self._busy: Counter[str] = Counter()
        self._closed = False

    def run[T](self, owner: str, profile: str, work: Callable[[Desk], T]) -> T:
        """Do something at the desk of a person. Whether they may use the profile is asked before.

        Work that takes too long is not stopped, because the next request profits from what
        it reads.
        """
        until = time.monotonic() + self._patience
        self._enter(owner)
        try:
            desk = self._wait(self._desk(owner, profile), until)
            working = self._submit(partial(work, desk))
        except BaseException:
            self._leave(owner)
            raise
        working.add_done_callback(lambda _: self._leave(owner))
        return self._wait(working, until)

    def forget(self, owner: str) -> None:
        """Start over after a person changed their accounts."""
        with self._lock:
            self._kept = {key: kept for key, kept in self._kept.items() if key[0] != owner}

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _desk(self, owner: str, profile: str) -> Future[Desk]:
        key = owner, profile
        with self._lock:
            now = self._clock()
            self._kept = {name: kept for name, kept in self._kept.items() if kept.until > now}
            if found := self._kept.get(key):
                return found.opening
            opened = [name for name, kept in self._kept.items() if kept.opening.done()]
            for name in opened[: max(0, len(self._kept) - DESKS + 1)]:
                del self._kept[name]
            kept = _Kept(self._submit(partial(self._open, owner, profile)))
            self._kept[key] = kept

        def opened_now(opening: Future[Desk]) -> None:
            failed = opening.cancelled() or opening.exception() is not None
            kept.until = -math.inf if failed else self._clock() + KEPT

        kept.opening.add_done_callback(opened_now)
        return kept.opening

    def _open(self, owner: str, profile: str) -> Desk:
        session = self._gate.session(owner, self._context)
        return Desk(session, self._context, profile, self._files, alive=self._alive)

    def _alive(self) -> None:
        if self._closed:
            raise Unavailable("Turul is stopping")

    def _submit[T](self, work: Callable[[], T]) -> Future[T]:
        try:
            return self._pool.submit(work)
        except RuntimeError:
            raise Unavailable("Turul is stopping") from None

    def _enter(self, owner: str) -> None:
        with self._lock:
            if self._busy[owner] >= EACH:
                raise Conflict(f"you already have {EACH} lookups running", "too_many_lookups")
            if self._busy.total() >= ALL:
                raise Unavailable("Turul is busy. Try again in a moment", "busy")
            self._busy[owner] += 1

    def _leave(self, owner: str) -> None:
        with self._lock:
            self._busy[owner] -= 1
            # Removes everybody who has none.
            self._busy = +self._busy

    @staticmethod
    def _wait[T](work: Future[T], until: float) -> T:
        wait([work], max(0.0, until - time.monotonic()))
        if not work.done():
            raise Unavailable(
                "Turul is still reading what this needs. Try again in a moment", "still_reading"
            )
        if work.cancelled():
            raise Unavailable("Turul is stopping")
        return work.result()


__all__ = ["Desks"]

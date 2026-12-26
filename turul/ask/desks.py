"""Desks of people and of their coding agents, kept for a minute.

Opening one lists every repository of a profile, and the first time it also reads them. That
can take longer than anybody waits for an answer, so it goes on when a request gives up. The
same request finds what became of it.
"""

from __future__ import annotations

import math
import threading
import time
from collections import Counter
from collections.abc import Callable, Hashable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial
from typing import Any

from ..access import Gate
from ..errors import Conflict, Unavailable
from ..storage import Files
from ..workspace import Context
from .desk import Desk

# Seconds a desk is used after it was opened, and a result waits for who asked for it.
# Then the seconds that one request waits.
KEPT = 60.0
PATIENCE = 25.0
DESKS = 50
THREADS = 16
# How many lookups run at the same time, for one person and for all.
EACH = 6
ALL = 24


@dataclass
class _Kept[T]:
    work: Future[T]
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
        self._kept: dict[tuple[str, str, bool], _Kept[Desk]] = {}
        self._working: dict[tuple[str, str, bool, Hashable], _Kept[Any]] = {}
        self._busy: Counter[str] = Counter()
        self._closed = False

    def run[T](
        self,
        owner: str,
        profile: str,
        key: Hashable,
        work: Callable[[Desk], T],
        for_models: bool = False,
    ) -> T:
        """Do something at the desk of a person. Whether they may use the profile is asked before.

        Work that takes too long is not stopped. Whoever asks for the same ``key`` again gets
        what became of it. ``for_models`` leaves out what models may not be shown.
        """
        until = time.monotonic() + self._patience
        name = owner, profile, for_models, key
        with self._lock:
            self._working = self._current(self._working)
            kept = self._working.get(name)
        if kept is None:
            self._enter(owner)
            try:
                desk = self._wait(self._desk(owner, profile, for_models), until)
                kept = self._start(name, partial(work, desk))
            except BaseException:
                self._leave(owner)
                raise
            kept.work.add_done_callback(lambda _: self._leave(owner))
        try:
            return self._wait(kept.work, until)
        finally:
            with self._lock:
                if kept.work.done() and self._working.get(name) is kept:
                    del self._working[name]

    def forget(self, owner: str) -> None:
        """Start over after a person changed their accounts."""
        with self._lock:
            self._kept = {key: kept for key, kept in self._kept.items() if key[0] != owner}
            self._working = {key: kept for key, kept in self._working.items() if key[0] != owner}

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _current[K, T](self, all_: dict[K, _Kept[T]]) -> dict[K, _Kept[T]]:
        now = self._clock()
        return {name: kept for name, kept in all_.items() if kept.until > now}

    def _start[T](self, name: tuple[str, str, bool, Hashable], work: Callable[[], T]) -> _Kept[T]:
        with self._lock:
            # Somebody else may have started it since.
            if kept := self._working.get(name):
                return kept
            kept = self._working[name] = _Kept(self._submit(work))
        kept.work.add_done_callback(lambda _: setattr(kept, "until", self._clock() + KEPT))
        return kept

    def _desk(self, owner: str, profile: str, for_models: bool) -> Future[Desk]:
        key = owner, profile, for_models
        with self._lock:
            self._kept = self._current(self._kept)
            if found := self._kept.get(key):
                return found.work
            opened = [name for name, kept in self._kept.items() if kept.work.done()]
            for name in opened[: max(0, len(self._kept) - DESKS + 1)]:
                del self._kept[name]
            kept = _Kept(self._submit(partial(self._open, owner, profile, for_models)))
            self._kept[key] = kept

        def opened_now(opening: Future[Desk]) -> None:
            failed = opening.cancelled() or opening.exception() is not None
            kept.until = -math.inf if failed else self._clock() + KEPT

        kept.work.add_done_callback(opened_now)
        return kept.work

    def _open(self, owner: str, profile: str, for_models: bool) -> Desk:
        session = self._gate.session(owner, self._context)
        return Desk(
            session,
            self._context,
            profile,
            self._files,
            for_models=for_models,
            alive=self._alive,
        )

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

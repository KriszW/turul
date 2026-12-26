"""Parses untrusted source in processes that hold nothing worth stealing.

Parsers are native code that reads whatever people commit. Each comparison gets processes of
its own with an empty environment. On Linux they cannot open files, connect anywhere or
start programs once they are ready. A file that crashes or stalls a parser is reported as
unparsed, and the server, which holds accounts and model keys, carries on.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from pydantic import TypeAdapter, ValidationError

from ..errors import Unavailable
from .languages import parse_file, walker_for
from .model import FileGraph, frozen

log = logging.getLogger("turul.parsers")
COUNT = max(1, min(4, os.cpu_count() or 1))
# Files that justify another process.
SHARE = 25
SECONDS = 60.0
STARTING = 30.0
MAX_LOST = 5
MAX_REPLY = 200_000_000
MEMORY = 2 * 1024**3
ROOT = str(Path(__file__).parent.parent.parent)
CODE = (
    "import sys; sys.path[:] = sys.argv[1:]; from turul.intelligence.isolated import serve; serve()"
)
# The folders this process loads from, because "-I" leaves some of them out.
FOLDERS = (ROOT, *(path for path in sys.path if os.path.isabs(path)))
COMMAND = (sys.executable, "-I", "-c", CODE, *FOLDERS)
READY = b"ready"
_GRAPH = TypeAdapter(FileGraph)


def packed(graph: FileGraph) -> bytes:
    """A parsed file as data that ``thawed`` reads again."""
    return _GRAPH.dump_json(graph)


def _send(stream: IO[bytes], data: bytes) -> None:
    stream.write(len(data).to_bytes(4, "big"))
    stream.write(data)


def _receive(stream: IO[bytes], limit: int = 2**32) -> bytes:
    head = stream.read(4)
    size = int.from_bytes(head, "big")
    if len(head) < 4 or size > limit:
        raise EOFError
    data = stream.read(size)
    if len(data) < size:
        raise EOFError
    return data


# --- in the parser process --------------------------------------------------------------


def _confine() -> None:
    """Everything is loaded and the pipes are open, so nothing else is needed."""
    if sys.platform != "linux":
        return
    import resource

    # If memory runs out, this process has to go and not the worker.
    Path("/proc/self/oom_score_adj").write_text("1000")
    for what, most in (
        (resource.RLIMIT_AS, MEMORY),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_NPROC, 0),
        (resource.RLIMIT_NOFILE, 0),
    ):
        resource.setrlimit(what, (most, most))


def serve() -> None:
    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    # Nothing but answers may reach the pipe.
    sys.stdout = sys.stderr
    _confine()
    _send(outgoing, READY)
    outgoing.flush()
    while True:
        try:
            path, settings = json.loads(_receive(incoming))
            data = _receive(incoming)
        except EOFError:
            return
        _send(outgoing, packed(parse_file(path, data, settings)))
        outgoing.flush()


# --- in the worker ----------------------------------------------------------------------


def hide_memory() -> None:
    """Keep other processes of the same user from reading this one's memory."""
    if sys.platform == "linux":
        PR_SET_DUMPABLE = 4
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)


@contextmanager
def _deadline(process: subprocess.Popen[bytes], seconds: float) -> Iterator[None]:
    timer = threading.Timer(seconds, process.kill)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


class _Lane:
    """One parser process, replaced whenever a file was too much for it."""

    def __init__(self, command: Sequence[str]):
        self._command = command
        self._process: subprocess.Popen[bytes] | None = None

    def _start(self, seconds: float) -> subprocess.Popen[bytes]:
        env = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}
        try:
            process = self._process = subprocess.Popen(  # noqa: S603 - a fixed command without a shell
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=tempfile.gettempdir(),
                env=env,
            )
            assert process.stdout
            with _deadline(process, seconds):
                if _receive(process.stdout, len(READY)) == READY:
                    return process
        except (OSError, EOFError):
            pass
        self.close()
        raise Unavailable("the source parser cannot be started")

    def ask(self, header: bytes, data: bytes, seconds: float) -> FileGraph | None:
        """The facts of one file, or None when the parser did not survive it."""
        process = self._process or self._start(max(seconds, STARTING))
        assert process.stdin and process.stdout
        try:
            with _deadline(process, seconds):
                _send(process.stdin, header)
                _send(process.stdin, data)
                process.stdin.flush()
                reply = _receive(process.stdout, MAX_REPLY)
            return thawed(reply)
        except (OSError, EOFError, ValueError, ValidationError):
            self.close()
            return None

    def close(self) -> None:
        process, self._process = self._process, None
        if process:
            process.kill()
            process.communicate()


def thawed(reply: bytes) -> FileGraph:
    """Answers are checked data, never objects that could run something here."""
    graph = _GRAPH.validate_json(reply)
    for entity in graph.entities:
        entity.type, entity.handler = frozen(entity.type), frozen(entity.handler)
    for item in graph.references:
        item.receiver, item.payload = frozen(item.receiver), frozen(item.payload)
        item.text = frozen(item.text)
    return graph


class Parsers:
    """The parser processes of one piece of work. ``alive`` raises when the work should stop."""

    def __init__(
        self,
        alive: Callable[[], None] = lambda: None,
        *,
        count: int = COUNT,
        seconds: float = SECONDS,
        command: Sequence[str] = COMMAND,
    ):
        self._alive = alive
        self._seconds = seconds
        self._lanes = [_Lane(command) for _ in range(count)]
        self._lock = threading.Lock()
        self._lost = 0

    def __enter__(self) -> Parsers:
        return self

    def __exit__(self, *_: object) -> None:
        for lane in self._lanes:
            lane.close()

    def __call__(
        self, files: Sequence[tuple[str, bytes]], settings: dict[str, str]
    ) -> list[FileGraph]:
        found: list[FileGraph | None] = [None] * len(files)
        todo = iter(range(len(files)))
        stop = threading.Event()

        def work(lane: _Lane) -> None:
            try:
                while not stop.is_set():
                    with self._lock:
                        number = next(todo, None)
                    if number is None:
                        return
                    self._alive()
                    found[number] = self._parse(lane, *files[number], settings)
            except BaseException:
                stop.set()
                raise

        lanes = self._lanes[: 1 + len(files) // SHARE]
        with ThreadPoolExecutor(len(lanes), thread_name_prefix="turul-parse") as pool:
            for done in [pool.submit(work, lane) for lane in lanes]:
                done.result()
        return [graph for graph in found if graph]

    def _parse(self, lane: _Lane, path: str, data: bytes, settings: dict[str, str]) -> FileGraph:
        header = json.dumps((path, settings)).encode()
        if graph := lane.ask(header, data, self._seconds):
            return graph
        with self._lock:
            self._lost += 1
            lost = self._lost
        log.warning("a parser did not survive a file")
        if lost > MAX_LOST:
            raise Unavailable("the source keeps stopping the parser, so it cannot be compared")
        walker = walker_for(path)
        return FileGraph(path, walker.language if walker else "", "", broken=True)

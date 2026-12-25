"""Parsing in separate processes: the same facts, and nothing a hostile file can reach."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from turul.errors import Unavailable
from turul.intelligence.analyze import parse_here, supported
from turul.intelligence.isolated import FOLDERS, MAX_LOST, ROOT, Parsers

SHOP = Path(__file__).parent.parent / "lab" / "shop"
SOURCES = [
    (path.relative_to(SHOP).as_posix(), path.read_bytes())
    for path in sorted(SHOP.rglob("*"))
    if path.is_file() and supported(path.name) and path.suffix not in (".json", ".mod")
]
# A parser with weaknesses that a real one should not have.
WEAK = """
import os, socket, sys, time
sys.path[:] = sys.argv[1:]
from turul.intelligence import isolated
from turul.intelligence.model import FileGraph
def attempt(act):
    try: act(); return "possible"
    except OSError: return "refused"
def parse(path, data, settings):
    if path.startswith("crash"): os._exit(139)
    if path.startswith("stall"): time.sleep(60)
    if path.startswith("print"): print("noise")
    if path.startswith("lie"): return FileGraph(7, "", "")
    if path.startswith("reach"):
        return FileGraph(path, "", "", scopes=[
            attempt(lambda: open(sys.argv[1] + "/pyproject.toml")),
            attempt(lambda: socket.socket()),
            attempt(lambda: os.fork()),
            *os.environ,
        ])
    return FileGraph(path, "", "")
isolated.parse_file = parse
isolated.serve()
"""


@pytest.fixture
def weak():
    command = (sys.executable, "-I", "-c", WEAK, *FOLDERS)
    with Parsers(count=1, seconds=3, command=command) as parsers:
        yield parsers


def test_separate_processes_find_the_same_facts():
    assert {Path(path).suffix for path, _ in SOURCES} >= {".cs", ".ts", ".py", ".go", ".java"}
    settings = {"npm:": "shop"}
    many = [(f"{number}/{path}", data) for number in range(4) for path, data in SOURCES]
    with Parsers(count=3) as parsers:
        assert parsers(many, settings) == parse_here(many, settings)
        assert parsers([], settings) == []


@pytest.mark.parametrize("steps", [10, 3000])
def test_long_chains_survive_the_way_back(steps):
    code = "class A { void M(B b) { " + "b = b.With(1);\n" * steps + "} }"
    with Parsers(count=1) as parsers:
        [graph] = parsers([("a.cs", code.encode())], {})
    assert [graph] == parse_here([("a.cs", code.encode())], {})
    assert len(graph.references) >= steps and not graph.broken


def test_a_file_that_stops_the_parser_is_only_unparsed(weak):
    names = ["crash.py", "a.py", "stall.ts", "print.py", "lie.go", "b.py"]
    started = time.monotonic()
    found = weak([(name, b"") for name in names], {})
    assert time.monotonic() - started < 30
    assert [graph.path for graph in found] == names
    assert [graph.path for graph in found if graph.broken] == ["crash.py", "stall.ts", "lie.go"]
    assert found[2].language == "typescript"


def test_a_source_that_keeps_stopping_the_parser_is_refused(weak):
    with pytest.raises(Unavailable, match="keeps stopping"):
        weak([(f"crash{number}.py", b"") for number in range(MAX_LOST + 1)], {})


def test_a_cancelled_review_stops_parsing():
    class Cancelled(Exception):
        pass

    asked = []

    def alive():
        asked.append(1)
        if len(asked) > 3:
            raise Cancelled

    with Parsers(alive, count=2) as parsers, pytest.raises(Cancelled):
        parsers([(f"{number}.py", b"x = 1") for number in range(200)], {})
    assert len(asked) < 10


@pytest.mark.parametrize(
    "command",
    [
        ("no-such-program",),
        (sys.executable, "-c", "raise SystemExit(1)"),
        (sys.executable, "-c", "print('hello, this is something else')"),
    ],
)
def test_a_parser_that_cannot_start_is_an_outage(command):
    with (
        Parsers(count=1, command=command) as parsers,
        pytest.raises(Unavailable, match="cannot be started"),
    ):
        parsers([("a.py", b"")], {})


def test_parsers_are_given_no_secrets(weak, monkeypatch):
    monkeypatch.setenv("TURUL_POSTGRES", "postgresql://private")
    [graph] = weak([("reach.py", b"")], {})
    assert not [name for name in graph.scopes if name.startswith("TURUL")]


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux confines parsers further")
class TestLinux:
    def test_parsers_cannot_open_connect_or_start_anything(self, weak):
        [graph] = weak([("reach.py", b"")], {})
        assert graph.scopes[:3] == ["refused"] * 3

    def test_memory_shortage_ends_the_parser_and_not_the_worker(self, weak):
        weak([("a.py", b"")], {})
        parser = weak._lanes[0]._process.pid
        assert Path(f"/proc/{parser}/oom_score_adj").read_text().strip() == "1000"
        assert int(Path("/proc/self/oom_score_adj").read_text()) < 1000

    def test_the_memory_of_the_worker_is_closed_to_other_processes(self):
        code = (
            "from turul.intelligence.isolated import hide_memory\n"
            "{}print('ready', flush=True)\ninput()"
        )
        for call, readable in (("", True), ("hide_memory()\n", False)):
            with subprocess.Popen(
                [sys.executable, "-c", code.format(call)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                cwd=ROOT,
            ) as process:
                assert process.stdout.readline() == b"ready\n"
                try:
                    Path(f"/proc/{process.pid}/environ").read_bytes()
                    opened = True
                except PermissionError:
                    opened = False
                process.communicate(b"\n")
                assert opened is readable

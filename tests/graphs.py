from __future__ import annotations

from textwrap import dedent

from turul.intelligence.analyze import Analyzer, Snapshot
from turul.intelligence.graph import World
from turul.intelligence.rules import Comparison


def snapshot(revision: str, files: dict[str, str]) -> Snapshot:
    return Snapshot(revision, {path: dedent(text).encode() for path, text in files.items()})


def comparison(**sources) -> Comparison:
    """Each source is one dict of files, or a (base, changed files) pair.

    In the changed files, None deletes a path. The first source is the primary.
    """
    pairs = {}
    for name, value in sources.items():
        base, changes = value if isinstance(value, tuple) else (value, {})
        head = {path: text for path, text in {**base, **changes}.items() if text is not None}
        found = Analyzer().pair(
            name, snapshot("base", base), snapshot("head" if changes else "base", head)
        )
        pairs[name] = (found.base, found.head)
    return Comparison(next(iter(sources)), pairs)


def world(**sources) -> World:
    return comparison(**sources).head


def rules(found: Comparison, facts=()) -> list[str]:
    return sorted(item.rule for item in found.candidates(facts))

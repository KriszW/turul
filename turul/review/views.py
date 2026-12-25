"""What an authorized person can look at behind a review.

Only file listings and the graph are stored. Text is read again, with the reader's own
accounts, each time someone asks for it.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import datetime

from ..contracts import (
    ContextReport,
    Diff,
    DiffFile,
    Fact,
    Finding,
    GraphEdge,
    GraphNode,
    GraphView,
    Pin,
    Review,
)
from ..errors import Conflict, NotFound
from ..privacy import Tokenizer
from ..providers.sdk import FileEntry
from ..workspace import ProfileFile
from .collect import Collector
from .compare import side_by_side, text_of

MAX_NODES = 400
TOO_LARGE = "This file is too large to show here."
BINARY = "This is not a text file."
INVISIBLE = "Only line endings, the encoding or the end of the file differ."


def committed(pin: Pin) -> str:
    """The repository revision of a pin, without the mark for uncommitted files."""
    return pin.head.split("+")[0]


# --- context ------------------------------------------------------------------------


def shielded(fact: Fact, tokenize: Tokenizer) -> Fact:
    """Logs and telemetry hold personal data that nobody needs in order to review code."""
    if not fact.sensitive:
        return fact
    replaced = 0

    def clean[T](value: T) -> T:
        nonlocal replaced
        if not isinstance(value, str):
            return value
        text, count = tokenize(value)
        replaced += count
        return text  # type: ignore[return-value]

    return fact.model_copy(
        update={
            "title": clean(fact.title),
            "reference": clean(fact.reference),
            "text": clean(fact.text),
            "attributes": {name: clean(value) for name, value in fact.attributes.items()},
            "redacted": replaced,
        }
    )


def context_report(review: Review, profile: ProfileFile, collector: Collector) -> ContextReport:
    """What tickets, builds, releases and telemetry say now."""
    if not review.pins:
        raise Conflict("this review has not read its sources yet", "no_result")
    revisions = {pin.source: committed(pin) for pin in review.pins}
    facts, gaps, _ = collector.context(
        profile,
        review.title,
        review.request.tickets,
        revisions,
        committed(review.pins[0]),
    )
    # One tokenizer, so the same person is recognizable across facts.
    tokenize = Tokenizer()
    return ContextReport(facts=[shielded(fact, tokenize) for fact in facts], gaps=gaps)


# --- files --------------------------------------------------------------------------


def _every(review: Review) -> Iterable[Finding]:
    assert review.result
    return (*review.result.findings, *review.result.signals, *review.result.dismissed)


def diff(
    review: Review, changes: list[dict], collector: Collector, source: str | None, path: str | None
) -> Diff:
    source = source or review.pins[0].source
    if source not in {pin.source for pin in review.pins}:
        raise NotFound("this source is not part of the review")
    assert review.result
    counts = {
        finding.fingerprint: {e.path for e in finding.evidence if e.source == source}
        for finding in review.result.findings
    }
    rows = [row for row in changes if row["source"] == source]
    files = [
        DiffFile(
            path=row["path"],
            status=row["status"],
            findings=sum(row["path"] in paths for paths in counts.values()),
        )
        for row in rows
    ]
    if path is None:
        selected = next((at for at, file in enumerate(files) if file.findings), 0)
        if not files:
            return Diff(source=source, files=[], selected=None, rows=[])
    else:
        selected = next((at for at, file in enumerate(files) if file.path == path), -1)
        if selected < 0:
            raise NotFound("this file did not change and no finding points at it")
    chosen = rows[selected]
    shown = Diff(source=source, files=files, selected=selected, rows=[])

    def text(side: dict | None) -> str | None:
        """The text of one side, or None with a note in ``shown``."""
        nonlocal shown
        if side is None:
            return ""
        if side.get("pending"):
            return next(f.text or "" for f in review.request.pending if f.path == chosen["path"])
        entry = FileEntry(chosen["path"], side["digest"])
        data = collector.read(source, side["revision"], entry)
        found = None if data is None else text_of(data)
        if found is None:
            shown = shown.model_copy(update={"note": TOO_LARGE if data is None else BINARY})
        return found

    before, after = text(chosen["base"]), text(chosen["head"])
    if before is None or after is None:
        return shown
    marks: dict[tuple[str, int], list[str]] = defaultdict(list)
    for finding in _every(review):
        for item in finding.evidence:
            if (item.source, item.path) == (source, chosen["path"]):
                marks[(item.side, item.line)].append(finding.fingerprint)
    lines, truncated = side_by_side(before, after, marks)
    same = chosen["status"] == "modified" and all(row.kind in ("same", "gap") for row in lines)
    return shown.model_copy(
        update={"rows": lines, "truncated": truncated, "note": INVISIBLE if same else None}
    )


# --- graph --------------------------------------------------------------------------


def graph_view(
    nodes: list[dict], edges: list[dict], expires: datetime, focus: str | None, depth: int
) -> GraphView:
    """The whole graph, or what is within ``depth`` steps of one node."""
    known = {node["id"]: node for node in nodes}
    beside: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        beside[edge["origin"]].add(edge["target"])
        beside[edge["target"]].add(edge["origin"])
    if focus is not None and focus not in known:
        raise NotFound("this node is not part of the graph")
    changed = [node["id"] for node in nodes if node["change"] != "unchanged"]
    starts = [focus] if focus is not None else changed or list(known)
    # Breadth first, so what is closest to the change survives when there is too much.
    reached = dict.fromkeys(starts, 0)
    queue = deque(starts)
    while queue:
        name = queue.popleft()
        if focus is not None and reached[name] == depth:
            continue
        for other in sorted(beside[name]):
            if other in known and other not in reached:
                reached[other] = reached[name] + 1
                queue.append(other)
    if focus is None:
        reached |= {name: 0 for name in known if name not in reached}
    kept = dict.fromkeys(list(reached)[:MAX_NODES])
    return GraphView(
        nodes=[GraphNode.model_validate(known[name]) for name in kept],
        edges=[
            GraphEdge.model_validate(edge)
            for edge in edges
            if edge["origin"] in kept and edge["target"] in kept
        ],
        truncated=len(reached) > len(kept),
        expires_at=expires,
    )


__all__ = ["context_report", "diff", "graph_view", "shielded"]

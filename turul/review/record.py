"""What is kept of a review besides its result: the impact graph and changed files.

Nothing here holds source text, ticket text or logs. Those are read again, with the
reader's own accounts, whenever someone asks to see them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from ..contracts import (
    ChangeStats,
    Coverage,
    GraphEdge,
    GraphNode,
    ReviewRequest,
    ReviewResult,
)
from ..intelligence.graph import World
from ..privacy.dossier import EntityFact, LinkFact, TopicFact
from .collect import Material
from .engine import Outcome
from .evidence import Notebook

RESOLVED = {"exact", "declared", "inferred"}


def _identity(notebook: Notebook, alias: str) -> str:
    """A stable node ID. Aliases stay out of storage, or they could be reversed."""
    return hashlib.sha256(repr(notebook.aliases.key(alias)).encode()).hexdigest()[:16]


def graph(notebook: Notebook) -> tuple[list[dict], list[dict]]:
    """The changed entities and their surroundings, under the names people know."""
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    for alias, fact in notebook.facts.items():
        atom = notebook.atoms.get(alias)
        if atom is None:
            continue
        if isinstance(fact, EntityFact | TopicFact):
            nodes.append(
                GraphNode(
                    id=_identity(notebook, alias),
                    source=atom.source,
                    side=fact.side,
                    kind=fact.kind if isinstance(fact, EntityFact) else "topic",
                    name=atom.name,
                    language=atom.language,
                    path=atom.path,
                    line=atom.line,
                    change=fact.change,
                )
            )
        if isinstance(fact, TopicFact):
            here = _identity(notebook, alias)
            for kind, ends in (("publish", fact.publishers), ("subscribe", fact.subscribers)):
                for end in ends:
                    there = _identity(notebook, end)
                    edges.append(
                        GraphEdge(
                            kind=kind,
                            origin=there if kind == "publish" else here,
                            target=here if kind == "publish" else there,
                            resolution="exact",
                            path=notebook.atoms[end].path,
                            line=notebook.atoms[end].line,
                        )
                    )
        elif isinstance(fact, LinkFact) and fact.target and fact.resolution in RESOLVED:
            edges.append(
                GraphEdge(
                    kind=fact.kind,
                    origin=_identity(notebook, fact.origin),
                    target=_identity(notebook, fact.target),
                    resolution=fact.resolution,  # type: ignore[arg-type]
                    path=atom.path,
                    line=atom.line,
                )
            )
    return (
        [node.model_dump(mode="json") for node in nodes],
        [edge.model_dump(mode="json") for edge in edges],
    )


def artifacts(outcome: Outcome, material: Material) -> dict[str, list[dict]]:
    nodes, edges = graph(outcome.notebook)
    return {
        "nodes": nodes,
        "edges": edges,
        "changes": material.changes,
        "evidence": [outcome.evidence.model_dump(mode="json")],
    }


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def limitations(material: Material, request: ReviewRequest, models: Iterable[str]) -> list[str]:
    """What this particular review could not know, in words for the person reading it."""
    world: World = material.comparison.head
    found = []
    if not list(models):
        found.append("Only the built-in rules ran. No model looked at this change.")
    if world.gaps:
        found.append(
            f"{_count(world.gaps, 'call was', 'calls were')} not resolved to a definition, "
            "usually because of a library or a value known only at run time."
        )
    dynamic = sum(len(file.gaps) for item in world.graphs.values() for file in item.files.values())
    if dynamic:
        found.append(
            f"{_count(dynamic, 'topic, route or setting name is', 'topics, routes or setting names are')}"
            " built at run time, so nothing could be linked to them."
        )
    if any(True for _ in world.endpoints()):
        found.append("Request and response bodies of HTTP endpoints are not compared.")
    unchosen = [
        pin.source
        for pin in material.pins
        if pin.role == "related" and pin.source not in request.related
    ]
    if unchosen:
        found.append(
            f"{', '.join(unchosen)}: compared at the default branch, which can differ from "
            "what is deployed."
        )
    if request.pending:
        found.append("Uncommitted files were taken as sent and exist in no repository.")
    if material.excluded:
        found.append(
            f"{_count(material.excluded, 'changed file is', 'changed files are')} excluded by the "
            "profile and was not analyzed."
            if material.excluded == 1
            else f"{material.excluded} changed files are excluded by the profile and were not analyzed."
        )
    return found


def result(
    outcome: Outcome,
    material: Material,
    request: ReviewRequest,
    models: Iterable[str],
    usage_complete: bool,
) -> ReviewResult:
    comparison = material.comparison
    changes = [change for delta in comparison.deltas.values() for change in delta.changes]
    return ReviewResult(
        findings=outcome.findings,
        dismissed=outcome.dismissed,
        signals=outcome.signals,
        coverage=Coverage(
            sources=material.sources,
            passes=outcome.passes,
            unresolved_calls=comparison.head.gaps,
            context_gaps=material.gaps,
            limitations=limitations(material, request, models),
        ),
        stats=ChangeStats(
            files=len(material.changes),
            entities_added=sum(change.kind == "added" for change in changes),
            entities_removed=sum(change.kind == "removed" for change in changes),
            entities_changed=sum(change.kind == "changed" for change in changes),
            links_checked=sum(
                resolution.status == "resolved"
                for links in comparison.head.outgoing.values()
                for _, resolution in links
            ),
        ),
        usage_complete=usage_complete,
    )


__all__ = ["artifacts", "graph", "limitations", "result"]

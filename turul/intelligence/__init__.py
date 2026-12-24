"""Compare two scoped snapshots, keeping citations on both sides of a change."""

from collections.abc import Mapping

from .graph import Snapshot
from .models import Analysis, Analyzer, Candidate, Change, Node
from .syntax import ANALYZERS


def difference(old: Node | None, new: Node | None):
    if old is None:
        return "added"
    if new is None:
        return "removed"
    if (old.signature, old.required) != (new.signature, new.required):
        return "type" if old.kind == "property" else "signature"
    if old.body != new.body:
        return "mapping" if old.kind == "mapping" else "body"
    return None


def analyze(
    before: dict[str, str],
    after: dict[str, str],
    *,
    analyzers: Mapping[str, Analyzer] = ANALYZERS,
) -> dict:
    base, head = Snapshot("base", before, analyzers), Snapshot("head", after, analyzers)
    unknown = set(base.unparsed + head.unparsed)
    direct = {
        (edge.source, edge.target)
        for edge in base.edges
        if edge.kind in {"calls", "references", "maps"}
    }
    report = Analysis(
        nodes=[*base.nodes.values(), *head.nodes.values()],
        edges=base.edges + head.edges,
        changes=[],
        candidates=[],
        unparsed_files={"base": base.unparsed, "head": head.unparsed},
        unsupported_files={"base": base.unsupported, "head": head.unsupported},
    )
    for symbol in sorted(base.symbols.keys() | head.symbols.keys()):
        old, new = base.symbols.get(symbol), head.symbols.get(symbol)
        kind = difference(old, new)
        if not kind:
            continue
        node = new or old
        if node.path in unknown:
            continue
        impact = (base.impact(old) if old else []) + (head.impact(new) if new else [])
        change = Change(
            path=node.path,
            line=node.line,
            kind=kind,
            before=old.id if old else None,
            after=new.id if new else None,
            impact=impact,
        )
        report.changes.append(change)
        if old and old.kind == "topic":
            # A topic can survive the deletion of the last publisher because
            # a subscription still declares it. Compare endpoints separately.
            continue
        if not old or kind not in {"removed", "type", "signature", "mapping"}:
            continue
        for dep in base.dependents.get(old.id, set()):
            # A subscriber depends on the route, not the publisher's local symbol.
            if (dep, old.id) not in direct:
                continue
            caller = base.nodes[dep]
            current = head.symbols.get(caller.symbol_id)
            if not current or current.body != caller.body or current.signature != caller.signature:
                continue
            if caller.kind in {"schema", "interface", "class"}:
                continue
            if old.kind == "property":
                rule = "removed_field" if not new else "changed_field_type"
            elif old.kind == "mapping":
                rule = "removed_mapping" if not new else "changed_mapping"
            else:
                rule = "removed_symbol" if not new else "changed_signature"
            report.candidates.append(
                Candidate(
                    path=node.path,
                    side=node.revision,
                    line=node.line,
                    rule=rule,
                    severity="high" if not new else "medium",
                    title=f"Check {old.name}: {rule.replace('_', ' ')}",
                    detail=f"{caller.name} at {current.path}:{current.line} is unchanged. "
                    "Check compatibility or update the dependent code.",
                    evidence=[old.id, caller.id, current.id] + ([new.id] if new else []),
                )
            )
    for topic, senders in base.producers.items():
        if head.producers.get(topic) or any(base.nodes[s].path in unknown for s in senders):
            continue
        for sender in sorted(senders):
            source = base.nodes[sender]
            for receiver in sorted(head.consumers.get(topic, ())):
                consumer = head.nodes[receiver]
                previous = base.symbols.get(consumer.symbol_id)
                if not previous or previous.id not in base.consumers.get(topic, ()):
                    continue
                current = head.symbols.get(source.symbol_id)
                location = current or source
                if not any(c.before == source.id for c in report.changes):
                    report.changes.append(
                        Change(
                            path=location.path,
                            line=location.line,
                            kind="body" if current else "removed",
                            before=source.id,
                            after=current.id if current else None,
                            impact=[consumer.id],
                        )
                    )
                report.candidates.append(
                    Candidate(
                        path=location.path,
                        side=location.revision,
                        line=location.line,
                        rule="missing_producer",
                        severity="medium",
                        title=f"No remaining indexed publisher for {topic}",
                        detail=f"{consumer.path}:{consumer.line} still subscribes. "
                        "Check routing and producers outside the indexed repositories.",
                        evidence=[source.id, previous.id, consumer.id, base.topics[topic].id],
                    )
                )
    report.candidates.sort(key=lambda c: (c.path, c.line, c.rule, c.evidence))
    return report.model_dump(mode="json")


__all__ = ["analyze"]

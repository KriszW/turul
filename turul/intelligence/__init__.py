"""Compare two scoped snapshots, keeping citations on both sides of a change."""

from .graph import Snapshot
from .models import Analysis, Candidate, Change, Node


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


def analyze(before: dict[str, str], after: dict[str, str]) -> dict:
    base, head = Snapshot("base", before), Snapshot("head", after)
    report = Analysis(
        nodes=[*base.nodes.values(), *head.nodes.values()],
        edges=base.edges + head.edges,
        changes=[],
        candidates=[],
    )
    for symbol in sorted(base.symbols.keys() | head.symbols.keys()):
        old, new = base.symbols.get(symbol), head.symbols.get(symbol)
        kind = difference(old, new)
        if not kind:
            continue
        node = new or old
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
        if not old or kind not in {"removed", "type", "signature", "mapping"}:
            continue
        for dep in base.dependents.get(old.id, set()):
            caller = base.nodes[dep]
            current = head.symbols.get(caller.symbol_id)
            if not current or current.body != caller.body or current.signature != caller.signature:
                continue
            if caller.kind in {"schema", "interface", "class"}:
                continue
            if old.kind == "topic":
                rule = "missing_producer"
            elif old.kind == "property":
                rule = "removed_field" if not new else "changed_field_type"
            elif old.kind == "mapping":
                rule = "removed_mapping" if not new else "changed_mapping"
            else:
                rule = "removed_symbol" if not new else "changed_signature"
            report.candidates.append(
                Candidate(
                    path=node.path,
                    line=node.line,
                    rule=rule,
                    severity="high" if not new else "medium",
                    title=f"Check {old.name}: {rule.replace('_', ' ')}",
                    detail=f"{caller.name} at {current.path}:{current.line} is unchanged. "
                    "Check compatibility or update the dependent code.",
                    evidence=[old.id, caller.id, current.id] + ([new.id] if new else []),
                )
            )
    report.candidates.sort(key=lambda c: (c.path, c.line, c.rule, c.evidence))
    return report.model_dump(mode="json")


__all__ = ["analyze"]

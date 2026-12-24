"""Resolve file-local observations against a single authorized source snapshot."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import PurePosixPath

from .models import Analyzer, Declaration, Edge, Node, Reference, Revision
from .syntax import ANALYZERS, digest

CONTRACTS = {"class", "schema", "interface"}
CALLABLES = {"function", "method"}


class Snapshot:
    def __init__(
        self,
        revision: Revision,
        files: dict[str, str],
        analyzers: Mapping[str, Analyzer] = ANALYZERS,
    ):
        self.revision = revision
        self.nodes: dict[str, Node] = {}
        self.symbols: dict[str, Node] = {}
        self.by_name: dict[str, list[Node]] = defaultdict(list)
        self.parent: dict[str, Node] = {}
        self.refs: dict[str, list[Reference]] = {}
        self.edges: list[Edge] = []
        self.dependents: dict[str, set[str]] = defaultdict(set)
        self.producers: dict[str, set[str]] = defaultdict(set)
        self.consumers: dict[str, set[str]] = defaultdict(set)
        self.topics: dict[str, Node] = {}
        self.unparsed: list[str] = []
        self.unsupported = 0
        for path in sorted(files):
            analyzer = analyzers.get(PurePosixPath(path).suffix.lower())
            if not analyzer:
                self.unsupported += 1
                continue
            parsed = analyzer.parse(path, files[path])
            if parsed is None:
                self.unparsed.append(path)
                continue
            self._index(path, analyzer.language, parsed)
        self._resolve()

    def _node(self, path: str, language: str, item: Declaration, symbol_id: str) -> Node:
        node = Node(
            id=digest(self.revision, symbol_id, item.signature, item.body, str(item.required)),
            symbol_id=symbol_id,
            revision=self.revision,
            language=language,
            path=path,
            line=item.line,
            name=item.name,
            kind=item.kind,
            signature=item.signature,
            body=item.body,
            required=item.required,
        )
        self.nodes[node.id] = self.symbols[symbol_id] = node
        return node

    def _index(self, path: str, language: str, file: Declaration) -> None:
        stack: list[tuple[Declaration, Node | None]] = [(file, None)]
        counts: Counter[str] = Counter()
        while stack:
            item, parent = stack.pop()
            key = digest(path, parent.symbol_id if parent else "", item.kind, item.name)
            node = self._node(path, language, item, digest(key, str(counts[key])))
            counts[key] += 1
            self.refs[node.id] = item.references
            self.by_name[node.name].append(node)
            if parent:
                self.parent[node.id] = parent
                self._edge(parent, node, "declares", node.line, "syntax")
            stack.extend((child, node) for child in reversed(item.children))

    def _edge(
        self,
        source: Node,
        target: Node,
        kind: str,
        line: int,
        provenance: str,
        *,
        via: Node | None = None,
        site: Node | None = None,
    ) -> None:
        evidence = [source.id, target.id]
        if via:
            evidence.append(via.id)
        if site and site != source:
            evidence.append(site.id)
        self.edges.append(
            Edge(
                source=source.id,
                target=target.id,
                kind=kind,
                revision=self.revision,
                provenance=provenance,
                evidence=evidence,
                path=(site or source).path,
                line=line,
            )
        )
        if kind == "delivers":
            self.dependents[source.id].add(target.id)
        elif kind != "declares" or target.kind in {"property", "mapping"}:
            self.dependents[target.id].add(source.id)

    def _lookup(self, owner: Node, name: str, kinds: set[str], contract: str = "") -> Node | None:
        # Do not guess among overloaded methods or unrelated same-name declarations.
        matches = [
            n
            for n in self.by_name.get(name, ())
            if n.kind in kinds
            and (not contract or self.parent[n.id].name == contract)
            and (n.repo == owner.repo or n.kind in CONTRACTS or contract)
        ]
        for scope in (
            [m for m in matches if m.path == owner.path],
            [m for m in matches if m.repo == owner.repo],
            matches,
        ):
            if scope:
                return scope[0] if len(scope) == 1 else None
        return None

    def _resolve(self) -> None:
        for node_id, refs in self.refs.items():
            owner = self.nodes[node_id]
            for ref in dict.fromkeys(refs):
                if ref.kind in {"produces", "consumes"}:
                    self._message(owner, ref)
                    continue
                kinds = CALLABLES if ref.kind == "calls" else CONTRACTS | {"property"}
                target = self._lookup(owner, ref.name, kinds, ref.contract)
                if target:
                    self._edge(owner, target, ref.kind, ref.line, "symbol")
        for name, topic in self.topics.items():
            for sender in sorted(self.producers[name]):
                for receiver in sorted(self.consumers[name]):
                    source, target = self.nodes[sender], self.nodes[receiver]
                    self._edge(source, target, "delivers", source.line, "message-name", via=topic)

    def _message(self, owner: Node, ref: Reference) -> None:
        topic = self.topics.get(ref.name)
        if not topic:
            topic = self._node(
                owner.path,
                owner.language,
                Declaration(ref.name, "topic", ref.line),
                digest("topic", ref.name),
            )
            self.topics[ref.name] = topic
        handler = self._lookup(owner, ref.handler, CALLABLES) if ref.handler else None
        endpoint = handler or owner
        endpoints = self.producers if ref.kind == "produces" else self.consumers
        endpoints[ref.name].add(endpoint.id)
        self._edge(endpoint, topic, ref.kind, ref.line, "message-syntax", site=owner)
        schema = self._lookup(endpoint, ref.contract or ref.name, CONTRACTS)
        if schema:
            self._edge(endpoint, schema, "references", ref.line, "message-contract", site=owner)

    def impact(self, node: Node) -> list[str]:
        pending = [node.id]
        visited = set()
        while pending:
            current = pending.pop()
            if current not in visited:
                visited.add(current)
                pending.extend(self.dependents.get(current, ()))
        return sorted(visited - {node.id})

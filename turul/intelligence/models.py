"""Language-neutral analyzer contract and versioned graph output."""

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, Field

Revision = Literal["base", "head"]
Kind = Literal[
    "file", "class", "interface", "schema", "property", "method", "function", "topic", "mapping"
]
Relation = Literal["calls", "references", "maps", "produces", "consumes"]
ChangeKind = Literal["added", "removed", "signature", "type", "body", "mapping"]
Rule = Literal[
    "removed_symbol",
    "changed_signature",
    "removed_field",
    "changed_field_type",
    "required_field",
    "missing_producer",
    "removed_mapping",
    "changed_mapping",
]


@dataclass(frozen=True)
class Reference:
    kind: Relation
    name: str
    line: int
    contract: str = ""
    handler: str = ""


@dataclass
class Declaration:
    """Signatures and bodies are structural digests, never full source text."""

    name: str
    kind: Kind
    line: int
    signature: str = ""
    body: str = ""
    required: bool = False
    children: list["Declaration"] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)


class Analyzer(Protocol):
    language: str

    def parse(self, path: str, text: str) -> Declaration | None:
        """Return a file declaration, or None when syntax cannot be reliably indexed."""
        ...


class Location(BaseModel):
    path: str
    line: int = Field(ge=1)


class Node(Location):
    id: str
    symbol_id: str
    revision: Revision
    language: str
    kind: Kind
    name: str
    signature: str
    body: str
    required: bool

    @property
    def repo(self) -> str:
        return self.path.partition("/")[0]


class Edge(Location):
    revision: Revision
    source: str
    target: str
    kind: Relation | Literal["declares", "delivers"]
    provenance: str
    evidence: list[str]


class Change(Location):
    kind: ChangeKind
    before: str | None
    after: str | None
    impact: list[str]


class Candidate(Location):
    side: Revision
    rule: Rule
    severity: Literal["high", "medium"]
    title: str
    detail: str
    evidence: list[str] = Field(min_length=2)


class Analysis(BaseModel):
    nodes: list[Node]
    edges: list[Edge]
    changes: list[Change]
    candidates: list[Candidate]
    unparsed_files: dict[Revision, list[str]]
    unsupported_files: dict[Revision, int]

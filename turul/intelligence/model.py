"""Versioned facts extracted from one source file, before any linking."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

EntityKind = Literal["module", "type", "function", "field", "variable", "endpoint"]
ReferenceKind = Literal[
    "call", "construct", "read", "use", "publish", "subscribe", "request", "config"
]
GapKind = Literal["dynamic_topic", "dynamic_route", "dynamic_config"]

# How to find the static type of an expression, evaluated later against a source:
#   ("self",) ("super",) ("type", name) ("name", identifier) ("member", expr, name)
#   ("result", expr | None, name) ("parameter", expr) ("box", expr) ("key", entity key)
#   ("message", id): the untyped value a message handler receives
Expr = tuple
# Literal text and expressions in order, for example ("/orders/", ("name", "id")).
Text = tuple

UNKNOWN: Expr = ("unknown",)
# Deeper than the graph ever follows a type. Every step of "a = a.next()" adds a level.
LEVELS = 16


def frozen(value: Expr | list | None, levels: int = LEVELS) -> Expr | None:
    """The same expression without what lies too deep, and with lists as tuples again."""
    if value is None:
        return None
    if not levels:
        return UNKNOWN
    return tuple(
        frozen(item, levels - 1) if isinstance(item, tuple | list) else item for item in value
    )


@dataclass(slots=True)
class Parameter:
    name: str
    type: str | None = None
    required: bool = True
    variadic: bool = False
    keyword_only: bool = False


@dataclass(slots=True)
class Entity:
    key: str
    kind: EntityKind
    name: str
    container: str
    path: str
    line: int
    end_line: int
    language: str
    body: str = ""
    parameters: list[Parameter] | None = None
    type: Expr | None = None
    value_class: str = "unknown"
    wire: str | None = None
    value: str | None = None
    method: str | None = None
    handler: Expr | None = None
    bases: list[str] = field(default_factory=list)
    traits: set[str] = field(default_factory=set)
    public: bool = True
    optional: bool = False
    open: bool = False


@dataclass(slots=True)
class Reference:
    kind: ReferenceKind
    origin: str
    name: str
    path: str
    line: int
    end_line: int
    receiver: Expr | None = None
    arguments: int | None = None
    named: tuple[str, ...] = ()
    awaited: bool = False
    dropped: bool = False
    write: bool = False
    text: Text | None = None
    method: str | None = None
    payload: Expr | None = None
    default: bool = False

    @property
    def identity(self) -> tuple:
        """Stable across edits that only move or reformat the code."""
        return (self.kind, self.origin, self.name, self.receiver, self.text, self.method)


@dataclass(slots=True)
class FileGraph:
    path: str
    language: str
    module: str
    # Modules whose public names are visible without qualification.
    scopes: list[str] = field(default_factory=list)
    # Local name -> (module, exported name), or (module, None) for a whole module.
    names: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    reexports: list[str] = field(default_factory=list)
    # C# global usings apply to every file of the source.
    globals: list[str] = field(default_factory=list)
    entities: list[Entity] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    gaps: list[tuple[GapKind, int]] = field(default_factory=list)
    broken: bool = False

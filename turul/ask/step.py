"""What a model answers: more lookups, or statements with evidence."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..contracts import Condition, Lookup, Tool


def _complete(schema: dict[str, Any]) -> None:
    """Some model services accept only fields that are always there."""
    schema["required"] = [*schema["properties"]]
    for part in schema["properties"].values():
        part.pop("default", None)


class Wanted(BaseModel):
    """A lookup as a model asks for it. The server checks it before it does anything."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_complete)

    tool: Tool
    about: str = ""
    sources: list[str] = Field(default_factory=list)
    reference: str = ""
    revision: str = ""
    first: int = 0
    last: int = 0
    table: str = ""
    since: str = ""
    until: str = ""
    filters: list[Condition] = Field(default_factory=list)
    group: list[str] = Field(default_factory=list)

    def checked(self) -> Lookup:
        return Lookup.model_validate(self.model_dump())


class Said(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    evidence: list[str]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_complete)

    lookups: list[Wanted] = Field(default_factory=list)
    answer: list[Said] = Field(default_factory=list)
    missing: str = ""


__all__ = ["Said", "Step", "Wanted"]

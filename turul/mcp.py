"""Read-only stdio bridge. No general HTTP tool or agent-selectable destination."""

import os
import re
from typing import Annotated, Literal

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from turul.config import Strict
from turul.intelligence.models import ChangeKind, Rule

Entity = Annotated[str, Field(pattern="^entity_[0-9a-f]{16}$")]
File = Annotated[str, Field(pattern="^file_[0-9a-f]{16}$")]


class StructuralChange(Strict):
    file: File
    change: ChangeKind
    before: Entity | None
    after: Entity | None
    affected: list[Entity]


class Hypothesis(Strict):
    index: int
    file: File
    rule: Rule
    severity: Literal["high", "medium"]
    evidence: list[Entity]


class Evidence(Strict):
    changes: list[StructuralChange]
    candidates: list[Hypothesis]


server = FastMCP("Turul", log_level="ERROR")


@server.tool()
async def review_evidence(review_id: str) -> dict:
    """Get pseudonymized structural changes and hypotheses for one completed review."""
    if not re.fullmatch("[0-9a-f]{32}", review_id):
        raise ValueError("Invalid review ID")
    url = httpx.URL(os.environ["TURUL_URL"])
    if (
        (url.scheme != "https" and not (url.scheme == "http" and url.host in {"127.0.0.1", "::1"}))
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ValueError("Expected trusted Turul URL")
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=90) as client:
            response = await client.get(
                str(url).rstrip("/") + f"/v1/evidence/{review_id}",
                headers={"Authorization": "Bearer " + os.environ["TURUL_TOKEN"]},
            )
            response.raise_for_status()
            return Evidence.model_validate_json(response.content).model_dump()
    except (KeyError, TypeError, ValueError, httpx.HTTPError):
        raise ValueError("Review not available") from None


if __name__ == "__main__":
    server.run(transport="stdio")

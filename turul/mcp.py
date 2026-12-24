"""Read-only stdio bridge. No general HTTP tool or agent-selectable destination."""

import os
import re

import httpx
from mcp.server.fastmcp import FastMCP

from turul.privacy import Aliases

server = FastMCP("Turul", log_level="ERROR")


@server.tool()
async def review_evidence(review_id: str) -> dict:
    """Get anonymized structural changes and supported hypotheses for one completed review."""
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
                str(url).rstrip("/") + f"/v1/reviews/{review_id}",
                headers={"Authorization": "Bearer " + os.environ["TURUL_TOKEN"]},
            )
            response.raise_for_status()
            result = response.json()["result"]
            return Aliases().project(result["changes"], result["findings"])
    except (KeyError, TypeError, ValueError, httpx.HTTPError):
        raise ValueError("Review not available") from None


if __name__ == "__main__":
    server.run(transport="stdio")

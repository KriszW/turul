"""Reads review evidence through ``turul mcp`` with the official MCP client.

    python agent.py PROGRAM ARGUMENTS...

Each argument is a JSON object for one call. Prints what was offered and answered.
"""

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(program: str, *calls: str) -> None:
    server = StdioServerParameters(command=program, args=["mcp"], env=dict(os.environ))
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        about = await session.initialize()
        tools = (await session.list_tools()).tools
        answers = [
            await session.call_tool("review_evidence", json.loads(arguments))
            for arguments in calls
        ]
    found = {
        "server": about.model_dump(mode="json", by_alias=True),
        "tools": [tool.model_dump(mode="json", by_alias=True) for tool in tools],
        "answers": [answer.model_dump(mode="json", by_alias=True) for answer in answers],
    }
    print(json.dumps(found))


asyncio.run(main(*sys.argv[1:]))
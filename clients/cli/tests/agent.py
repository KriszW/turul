"""Uses the tools of ``turul mcp`` with the official MCP client.

    python agent.py PROGRAM ARGUMENTS...

Starts the program and prints what it offers. Then each line of the input is one call, as a
JSON list of the tool and its arguments, and its answer is one line of the output.
"""

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def tell(value: object) -> None:
    print(json.dumps(value), flush=True)


async def main(program: str, *arguments: str) -> None:
    server = StdioServerParameters(command=program, args=[*arguments], env=dict(os.environ))
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tell([tool.name for tool in (await session.list_tools()).tools])
        while line := await asyncio.to_thread(sys.stdin.readline):
            answer = await session.call_tool(*json.loads(line))
            tell(answer.model_dump(mode="json", by_alias=True))


asyncio.run(main(*sys.argv[1:]))

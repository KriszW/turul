import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from turul.replay import Case, replay


def test_clean_case_is_not_used_as_ground_truth_input():
    case = Case(before={}, after={}, expected=["file:1:removed_symbol"])
    assert replay([case])["missed"] == 1


async def test_stdio_agent_tool():
    calls = []

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            assert self.path.startswith("/v1/evidence/")
            assert self.headers["Authorization"] == "Bearer simulated"
            if self.path.endswith("b"):
                self.send_error(403, "private denial")
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "changes": [
                            {
                                "change": "removed",
                                "file": "file_" + "a" * 16,
                                "before": "entity_" + "b" * 16,
                                "after": None,
                                "affected": [],
                            }
                        ],
                        "candidates": [],
                        **({"extra": "private@example.invalid"} if self.path.endswith("c") else {}),
                    }
                ).encode()
            )

    with HTTPServer(("127.0.0.1", 0), Fixture) as api:
        thread = Thread(target=api.serve_forever, daemon=True)
        thread.start()
        try:
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "turul.mcp"],
                env={
                    "TURUL_URL": f"http://127.0.0.1:{api.server_port}",
                    "TURUL_TOKEN": "simulated",
                },
            )
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                for identifier in ["a" * 32, "b" * 32, "c" * 32, "../"]:
                    response = await session.call_tool("review_evidence", {"review_id": identifier})
                    assert response.isError == (identifier != "a" * 32)
                    assert "private" not in response.model_dump_json()
                    if not response.isError:
                        assert "removed" in response.model_dump_json()
        finally:
            api.shutdown()
            thread.join()
        assert len(calls) == 3

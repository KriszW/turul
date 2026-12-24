"""Synthetic inputs only. No forwarding or host credentials."""

import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import trustme

CANARY = "private@example.invalid"
KEYS = json.loads(Path("/upstream.json").read_text())
META = {"name": "orders", "namespace": "shop", "resourceVersion": "42"}
LABELS = {"app": "orders"}
RESPONSES = {
    "/repos/example/buyer/commits": [{"sha": "c" * 40}],
    "/repos/example/buyer/contents/checkout.ts": (
        b"function checkout(order: Order) { return order.Id.toFixed(0); }\n"
        b'bus.subscribe("orders", checkout);\n'
    ),
    "/rest/api/3/issue/SHOP-42": {
        "key": "SHOP-42",
        "fields": {
            "summary": "Migrate order identifiers to strings",
            "description": f"Keep older checkout clients working. Contact {CANARY}.",
            "status": {"name": "In review"},
            "updated": "2026-12-01T09:00:00Z",
        },
    },
    "/api/v1/query": {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1796115600, "42"]}]},
    },
    "/api/v1/namespaces/shop/services": {
        "items": [{"metadata": META, "spec": {"selector": LABELS}}]
    },
    "/apis/apps/v1/namespaces/shop/deployments": {
        "items": [
            {
                "metadata": META,
                "spec": {
                    "replicas": 3,
                    "template": {
                        "metadata": {"labels": LABELS},
                        "spec": {"containers": [{"image": "example.invalid/shop:v1"}]},
                    },
                },
                "status": {"readyReplicas": 2},
            }
        ]
    },
    "/app/rest/builds": {
        "build": [
            {
                "id": 42,
                "buildTypeId": "Shop_Build",
                "status": "FAILURE",
                "finishDate": "20261201T090000+0000",
                "revisions": {"revision": [{"version": KEYS["head"]}]},
                "testOccurrences": {"count": 10, "passed": 9, "failed": 1},
            }
        ]
    },
    "/downloadBuildLog.html": f"ERROR synthetic checkout test failed for {CANARY}\n".encode(),
}


class Simulator(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, code=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            return self.reply({})
        if (
            self.headers.get("Authorization") != "Bearer " + KEYS["provider"]
            or path not in RESPONSES
        ):
            return self.reply({}, 403)
        self.reply(RESPONSES[path])

    def do_POST(self):
        if (
            self.path != "/v1/messages"
            or self.headers.get("Authorization") != "Bearer " + KEYS["model"]
        ):
            return self.reply({}, 403)
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024**2:
            return self.reply({}, 413)
        body = self.rfile.read(size).decode()
        if any(
            word in body
            for word in [CANARY, "Order.cs", "checkout.ts", "SHOP-42", KEYS["provider"]]
        ):
            return self.reply({}, 422)
        data = json.loads(body)
        prompt = data["messages"][0]["content"]
        evidence = json.loads(prompt.split("\n", 1)[1])
        decision = {"accepted": [c["index"] for c in evidence["candidates"]]}
        if data["model"] == "reject":
            decision["accepted"] = []
        answer = "invalid" if data["model"] == "malformed" else json.dumps(decision)
        self.reply(
            {
                "id": uuid4().hex,
                "type": "message",
                "role": "assistant",
                "model": data["model"],
                "content": [{"type": "text", "text": answer}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 72,
                    "output_tokens": 12,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            }
        )


if __name__ == "__main__":
    ca = trustme.CA()
    ca.cert_pem.write_to_path("/trust/ca.pem")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("fixtures").configure_cert(ctx)
    with ThreadingHTTPServer(("0.0.0.0", 8443), Simulator) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.serve_forever()

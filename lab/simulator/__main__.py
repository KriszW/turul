"""Serve the simulator over TLS: ``python -m lab.simulator --cert … --key …``."""

from __future__ import annotations

import argparse
import contextlib
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import Request, Simulator
from .imap import listen


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    sim: Simulator

    def setup(self) -> None:
        # Here rather than while accepting, so that a slow caller blocks nobody else.
        self.request.settimeout(self.timeout)
        self.request.do_handshake()
        super().setup()

    def answer(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        request = Request(
            self.command,
            f"{self.sim.base_url}{self.path}",
            {key.lower(): value for key, value in self.headers.items()},
            self.rfile.read(size),
        )
        response = self.sim.handle(request)
        self.send_response(response.status)
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = answer

    def log_message(self, *_: object) -> None:
        """Requests are available from ``/control/requests`` instead."""


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        """Callers that hang up or refuse the certificate are not worth a traceback."""


def main() -> None:
    parser = argparse.ArgumentParser("lab.simulator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--mail-port", type=int, help="where to answer IMAP, if anywhere")
    parser.add_argument("--url", help="how others reach it, by default https://127.0.0.1:PORT")
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    options = parser.parse_args()
    simulator = Simulator(options.url or f"https://127.0.0.1:{options.port}")
    server = Server((options.host, options.port), type("Bound", (Handler,), {"sim": simulator}))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(options.cert, options.key)
    server.socket = context.wrap_socket(
        server.socket, server_side=True, do_handshake_on_connect=False
    )
    if options.mail_port:
        mail = listen(simulator, options.host, options.mail_port, context)
        threading.Thread(target=mail.serve_forever, daemon=True).start()
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    main()

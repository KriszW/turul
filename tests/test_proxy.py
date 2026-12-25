"""Everything Turul asks of other systems can be forced through one proxy."""

from __future__ import annotations

import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lab.certificates import issue
from lab.simulator import Simulator
from lab.simulator.__main__ import Handler, Server
from tests.models import KEY, settings
from tests.test_rules import shop
from turul.errors import Invalid, Unavailable
from turul.inference import Rejected
from turul.inference.claude import ClaudeAdapter
from turul.inference.copilot import CopilotAdapter
from turul.privacy import ReviewAnswer
from turul.providers.sdk import Transport
from turul.review.evidence import Notebook
from turul.settings import Settings
from turul.web import http_client, tls
from turul.workspace import ModelFile

# No name server knows this host, so nothing can reach it except through the proxy.
HOST = "systems.test"
URL = f"https://{HOST}"


class Tunnel(BaseHTTPRequestHandler):
    """The part of an HTTP proxy that forwards TLS without looking inside."""

    allowed: set[str]
    asked: list[str]
    target: int

    def do_CONNECT(self) -> None:
        self.asked.append(self.path)
        if self.path not in self.allowed:
            self.send_error(403)
            return
        with socket.create_connection(("127.0.0.1", self.target)) as inside:
            self.send_response(200)
            self.end_headers()
            back = threading.Thread(target=self.copy, args=(inside, self.connection))
            back.start()
            self.copy(self.connection, inside)
            back.join(10)
        self.close_connection = True

    @staticmethod
    def copy(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def way_out(tmp_path, monkeypatch):
    issue(tmp_path, HOST)
    sim = Simulator(URL)
    systems = Server(("127.0.0.1", 0), type("Bound", (Handler,), {"sim": sim}))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    systems.socket = context.wrap_socket(
        systems.socket, server_side=True, do_handshake_on_connect=False
    )
    about = {"allowed": {f"{HOST}:443"}, "asked": [], "target": systems.server_address[1]}
    tunnel = type("Bound", (Tunnel,), about)
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), tunnel)
    proxy.daemon_threads = True
    for server in (systems, proxy):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    # What the environment says about proxies must not matter.
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "*")
    tunnel.sim, tunnel.ca = sim, tmp_path / "ca.pem"
    tunnel.url = f"http://127.0.0.1:{proxy.server_address[1]}"
    yield tunnel
    for server in (systems, proxy):
        server.shutdown()
        server.server_close()


def ask(way_out, adapter, sdk):
    compared = shop("orders", orders=102)
    dossier = Notebook(compared).plan(compared.candidates([]))["security"][0]
    definition = ModelFile(sdk=sdk, model="claude-sonnet-5", endpoint=f"{URL}/anthropic")
    configured = settings(proxy=way_out.url, ca_file=way_out.ca)
    return adapter(configured, definition, KEY).complete("Review.", dossier.text, ReviewAnswer)


def test_providers_are_asked_through_the_proxy(way_out):
    provider = Transport(URL, client=http_client(tls(way_out.ca), proxy=way_out.url))
    assert provider.json("/control/health")
    assert way_out.asked == [f"{HOST}:443"]


def test_nothing_goes_around_a_proxy_that_refuses(way_out):
    way_out.allowed.clear()
    client = http_client(tls(way_out.ca), proxy=way_out.url)
    provider = Transport(URL, client=client, sleep=lambda seconds: None)
    with pytest.raises(Unavailable):
        provider.json("/control/health")
    assert set(way_out.asked) == {f"{HOST}:443"}
    assert way_out.sim.requests == []


def test_claude_is_asked_through_the_proxy(way_out):
    assert ask(way_out, ClaudeAdapter, "anthropic").usage.input_tokens
    assert way_out.asked == [f"{HOST}:443"]


def test_a_refused_model_request_was_certainly_not_charged(way_out):
    way_out.allowed.clear()
    with pytest.raises(Rejected):
        ask(way_out, ClaudeAdapter, "anthropic")


@pytest.mark.runtime
def test_copilot_is_asked_through_the_proxy(way_out):
    assert ask(way_out, CopilotAdapter, "copilot").usage.input_tokens
    assert f"{HOST}:443" in way_out.asked


@pytest.mark.parametrize("address", ["egress:3128", "http://user:pass@egress", "socks5://egress"])
def test_only_a_plain_proxy_address_is_accepted(address):
    env = {
        "TURUL_POSTGRES": "postgresql://unused",
        "TURUL_MONGO": "mongodb://unused",
        "TURUL_CONTEXT": "context",
        "TURUL_GRANTS": "grants.yaml",
    }
    assert Settings.from_env(env | {"TURUL_PROXY": "http://egress:3128"}).proxy
    with pytest.raises(Invalid, match="TURUL_PROXY") as error:
        Settings.from_env(env | {"TURUL_PROXY": address})
    assert "pass" not in str(error.value)

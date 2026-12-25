"""Everything Turul asks of other systems can be forced through one proxy."""

from __future__ import annotations

import socket
import ssl
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lab.certificates import issue
from lab.simulator import Simulator
from lab.simulator.__main__ import Handler, Server
from lab.simulator.imap import Mailserver
from tests.conftest import basic
from tests.models import KEY, settings
from tests.test_rules import shop
from turul.errors import Invalid, Unavailable
from turul.inference import Rejected
from turul.inference.claude import ClaudeAdapter
from turul.inference.copilot import CopilotAdapter
from turul.privacy import ReviewAnswer
from turul.providers.imap import Imap
from turul.providers.sdk import ProviderEnv, Transport
from turul.review.evidence import Notebook
from turul.settings import Settings
from turul.web import connect, http_client, tls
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


@pytest.fixture
def mailbox(way_out, tmp_path):
    """A mail server at port 993 of the same host, and how a provider reaches it."""
    trust = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    trust.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                sock, _ = listener.accept()
                Mailserver(way_out.sim, trust.wrap_socket(sock, server_side=True)).serve()
            except ssl.SSLError:
                continue
            except OSError:
                return

    threading.Thread(target=serve, daemon=True).start()
    way_out.target = listener.getsockname()[1]
    way_out.allowed = {f"{HOST}:993"}

    def open_mailbox(**changes):
        env = {"verify": tls(way_out.ca), "proxy": way_out.url} | changes
        return Imap(
            "mail",
            Imap.options_model(host=HOST),
            ProviderEnv(
                credential=basic("alice", "sim-alice-imap-token"), connect=partial(connect, **env)
            ),
        )

    yield open_mailbox
    listener.close()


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


def test_mail_is_read_through_the_proxy(way_out, mailbox):
    mailbox().check()
    assert way_out.asked == [f"{HOST}:993"]
    assert {r.path for r in way_out.sim.requests} >= {"/imap/login", "/imap/examine"}


def test_a_mail_server_has_to_show_a_certificate_that_is_trusted(way_out, mailbox):
    with pytest.raises(Unavailable):
        mailbox(verify=True).check()
    assert way_out.sim.requests == []


def test_a_mail_server_that_the_proxy_refuses_is_not_reached(way_out, mailbox):
    way_out.allowed = {f"{HOST}:443"}
    with pytest.raises(Unavailable):
        mailbox().check()
    assert way_out.asked == [f"{HOST}:993"] and way_out.sim.requests == []


def test_a_proxy_with_encryption_of_its_own_cannot_be_used_for_mail(mailbox):
    with pytest.raises(Invalid, match="http://"):
        mailbox(proxy="https://egress:3128").check()


@pytest.mark.parametrize("answer", [b"", b"HTTP/1.1 200", b"SSH-2.0 200\r\n\r\n", b"x" * 100_000])
def test_a_proxy_that_answers_strangely_is_a_problem_and_not_a_way(answer):
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def serve():
            sock, _ = listener.accept()
            with sock:
                sock.recv(4096)
                sock.sendall(answer)

        threading.Thread(target=serve, daemon=True).start()
        with pytest.raises(Unavailable):
            connect(HOST, 993, proxy=f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=5)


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

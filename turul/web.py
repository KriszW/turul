"""Connections to other systems, all with the same trust and the same way out.

HTTP clients keep nothing between requests, so people can share one.
"""

from __future__ import annotations

import re
import socket
import ssl
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .errors import Invalid, Unavailable


def tls(ca_file: Path | None) -> ssl.SSLContext | bool:
    """Trust the public authorities, or only the private one an operator configured."""
    return ssl.create_default_context(cafile=ca_file) if ca_file else True


def http_client(
    verify: ssl.SSLContext | bool = True,
    timeout: float = 20,
    connections: int = 64,
    proxy: str | None = None,
) -> httpx.Client:
    """No redirects, no ambient proxies or credentials, and no cookies.

    A sign-in service may answer one person with a session cookie. Sending it along with
    the next person's request would mix up their identities.
    """
    return httpx.Client(
        trust_env=False,
        follow_redirects=False,
        verify=verify,
        proxy=proxy,
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        timeout=httpx.Timeout(timeout, connect=5),
        limits=httpx.Limits(max_connections=connections),
    )


def connect(
    host: str,
    port: int,
    verify: ssl.SSLContext | bool = True,
    proxy: str | None = None,
    timeout: float = 20,
) -> ssl.SSLSocket:
    """An encrypted connection to a system that does not speak HTTP.

    ``verify`` must not be shared with an HTTP client, which tells every system that it
    speaks HTTP.
    """
    trusted = verify
    if not isinstance(trusted, ssl.SSLContext):
        trusted = httpx.create_ssl_context(trust_env=False)
    way = urlsplit(proxy or "")
    if proxy and way.scheme != "http":
        raise Invalid("only a proxy with an http:// address can be used for this system")
    sock = None
    try:
        sock = socket.create_connection(
            (way.hostname, way.port or 80) if proxy else (host, port), timeout
        )
        if proxy:
            _tunnel(sock, host, port)
        return trusted.wrap_socket(sock, server_hostname=host)
    except (OSError, ValueError):
        if sock:
            sock.close()
        raise Unavailable("a provider could not be reached") from None


def _tunnel(sock: socket.socket, host: str, port: int) -> None:
    """Ask a proxy to pass everything on. The other side says nothing before this side does."""
    sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode("ascii"))
    answer = b""
    while b"\r\n\r\n" not in answer:
        part = sock.recv(4096)
        if not part or len(answer) > 65_536:
            raise ConnectionError
        answer += part
    if not re.match(rb"HTTP/1\.[01] 2\d\d\b", answer):
        raise ConnectionError

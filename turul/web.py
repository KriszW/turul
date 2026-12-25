"""HTTP clients that keep nothing between requests, so people can share one."""

from __future__ import annotations

import ssl
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx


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

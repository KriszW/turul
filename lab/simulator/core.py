"""A deterministic stand-in for every external system Turul talks to.

``Simulator.handle`` is a plain function from request to response. Unit tests call
it through ``httpx.MockTransport``; the lab serves the same object over TLS.
All identities, credentials and data are synthetic.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .company import load_company, stamp
from .repositories import Repository, load_shop


@dataclass
class Request:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes = b""
    user: str = ""

    @property
    def path(self) -> str:
        return urlsplit(self.url).path

    @property
    def query(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.url).query, keep_blank_values=True)

    def one(self, name: str, default: str = "") -> str:
        return self.query.get(name, [default])[0]

    def json(self) -> Any:
        return json.loads(self.body or b"null")

    def form(self) -> dict[str, str]:
        return {key: value[0] for key, value in parse_qs(self.body.decode()).items()}


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


def reply(value: Any, status: int = 200) -> Response:
    return Response(status, json.dumps(value).encode(), {"Content-Type": "application/json"})


def text(value: str, status: int = 200, kind: str = "text/plain") -> Response:
    return Response(status, value.encode(), {"Content-Type": kind})


class Stop(Exception):
    def __init__(self, status: int):
        self.status = status


Handler = Callable[..., Response]
ROUTES: list[tuple[str, re.Pattern[str], str, Handler]] = []


def route(method: str, pattern: str, service: str = "") -> Callable[[Handler], Handler]:
    """``service`` names the credential audience a caller must present."""

    def add(handler: Handler) -> Handler:
        ROUTES.append((method, re.compile(pattern + r"\Z"), service, handler))
        return handler

    return add


@dataclass
class Session:
    user: str
    service: str
    expires: float


USERS = {
    "alice": {"groups": ["engineers"]},
    "bob": {"groups": ["engineers"]},
    "eve": {"groups": []},
}
SERVICES = (
    "github",
    "gitlab",
    "azure-devops",
    "jira",
    "notion",
    "teamcity",
    "octopus",
    "aws",
    "azure",
    "gcp",
    "kubernetes",
    "adx",
    "prometheus",
    "microsoft-mail",
    "gmail",
    "imap",
    "anthropic",
)
MODES = (
    "careful",
    "dissent",
    "unsure",
    "refute",
    "uncited",
    "ungrounded",
    "malformed",
    "refuse",
    "cut-off",
)


class Simulator:
    def __init__(self, base_url: str = "http://127.0.0.1:9100", shop: Any = None):
        self.base_url = base_url
        self.lock = threading.RLock()
        self.shop: dict[str, Repository] = shop or load_shop()
        self.company = load_company()
        self.clock: Callable[[], float] = time.time
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.sessions: dict[str, Session] = {}
            for user in USERS:
                for service in SERVICES:
                    self.sessions[f"sim-{user}-{service}-token"] = Session(user, service, 2**40)
            # The company's own model key, which belongs to no person.
            self.sessions["sim-operator-anthropic-token"] = Session("operator", "anthropic", 2**40)
            self.denied: set[tuple[str, str]] = {("bob", "storefront"), ("eve", "*")}
            self.failures: list[dict[str, Any]] = []
            self.requests: list[Request] = []
            self.devices: dict[str, dict[str, Any]] = {}
            self.renewals: dict[str, dict[str, str]] = {}
            self.codes: dict[str, dict[str, str]] = {}
            self.model: dict[str, Any] = {"mode": "careful"}
            self.live: dict[str, Any] = {}

    def at(self, ago: float) -> datetime:
        """The time some days before now."""
        return stamp(self.clock(), ago)

    def client(self, **kwargs: Any) -> Any:
        """An in-memory httpx client connected to this simulator."""
        import httpx

        def send(request: httpx.Request) -> httpx.Response:
            answer = self.handle(
                Request(
                    request.method,
                    str(request.url),
                    {k.lower(): v for k, v in request.headers.items()},
                    request.read(),
                )
            )
            return httpx.Response(answer.status, content=answer.body, headers=answer.headers)

        return httpx.Client(transport=httpx.MockTransport(send), trust_env=False, **kwargs)

    # --- request handling ---------------------------------------------------

    def handle(self, request: Request) -> Response:
        # The controls must work whatever is broken, or nothing could be repaired.
        control = request.path.startswith("/control/")
        # A slow system must not make every other system slow.
        for rule in [] if control else self.failures:
            if (
                rule.get("delay")
                and rule.get("times") != 0
                and re.search(rule["path"], request.path)
            ):
                time.sleep(rule["delay"])
        with self.lock:
            if not control:
                self.requests.append(request)
            try:
                if not control and (failure := self._failure(request)):
                    return failure
                for method, pattern, service, handler in ROUTES:
                    match = pattern.match(request.path)
                    if method == request.method and match:
                        if service:
                            request.user = self._user(request, service)
                        return handler(self, request, *map(unquote, match.groups()))
                return reply({"message": "no such route in the simulator"}, 404)
            except Stop as stop:
                return reply(
                    {"message": "simulated upstream detail that must stay private"}, stop.status
                )

    def _failure(self, request: Request) -> Response | None:
        for rule in self.failures:
            if re.search(rule["path"], request.path):
                if rule.get("times") is not None:
                    if rule["times"] <= 0:
                        continue
                    rule["times"] -= 1
                if rule.get("status"):
                    return text(rule.get("body", "simulated outage"), rule["status"])
        return None

    def _token(self, request: Request) -> str:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return value
        if scheme.lower() == "basic":
            user, _, password = base64.b64decode(value).decode().partition(":")
            if user and not password.startswith(f"sim-{user}-"):
                raise Stop(401)
            return password
        if "Credential=" in value:
            return value.split("Credential=")[1].split("/")[0]
        return request.headers.get("x-api-key") or request.headers.get("x-octopus-apikey", "")

    def _user(self, request: Request, service: str) -> str:
        session = self.sessions.get(self._token(request))
        if not session or session.service != service or session.expires < self.clock():
            raise Stop(401)
        self.allow(session.user, service)
        return session.user

    def allow(self, user: str, resource: str) -> None:
        if (user, resource) in self.denied or (user, "*") in self.denied:
            raise Stop(403)

    def repository(self, request: Request, name: str) -> Repository:
        found = self.shop.get(name)
        if not found:
            raise Stop(404)
        if (request.user, name) in self.denied:
            raise Stop(404)
        return found


def _wrong(message: str) -> Response:
    return reply({"message": message}, 400)


@route("GET", r"/control/requests")
def _requests(sim: Simulator, request: Request) -> Response:
    wanted = request.one("path")
    return reply(
        [
            {
                "method": r.method,
                "url": r.url,
                "headers": r.headers,
                "body": r.body.decode("utf-8", "replace"),
            }
            for r in sim.requests
            if re.search(wanted, r.path)
        ]
    )


@route("POST", r"/control/reset")
def _reset(sim: Simulator, request: Request) -> Response:
    sim.reset()
    return reply({})


@route("POST", r"/control/deny")
def _deny(sim: Simulator, request: Request) -> Response:
    body = request.json()
    if body.get("user") not in USERS:
        return _wrong(f"user must be one of {', '.join(USERS)}")
    if body.get("resource") not in (resources := [*sim.shop, *SERVICES, "*"]):
        return _wrong(f"resource must be one of {', '.join(resources)}")
    sim.denied.add((body["user"], body["resource"]))
    return reply({})


@route("POST", r"/control/sign-out")
def _sign_out(sim: Simulator, request: Request) -> Response:
    """End a person's provider sign-ins early, for good unless they are ``renewable``."""
    body = request.json()
    if body.get("user") not in USERS:
        return _wrong(f"user must be one of {', '.join(USERS)}")
    for refresh, held in list(sim.renewals.items()):
        if held["user"] == body["user"] and held["service"] != "oidc":
            sim.sessions.pop(held["token"], None)
            if not body.get("renewable"):
                del sim.renewals[refresh]
    return reply({})


@route("POST", r"/control/fail")
def _fail(sim: Simulator, request: Request) -> Response:
    rule = request.json()
    try:
        re.compile(rule.get("path") or 0)
    except (TypeError, re.error):
        return _wrong("path must be a regular expression, such as ^/jira")
    if not all(isinstance(rule.get(name, 0), int | float) for name in ("status", "delay", "times")):
        return _wrong("status, delay and times must be numbers")
    if not rule.get("status") and not rule.get("delay"):
        return _wrong("a failure needs a status, such as 503, or a delay in seconds")
    sim.failures.append(rule)
    return reply({})


@route("POST", r"/control/recover")
def _recover(sim: Simulator, request: Request) -> Response:
    sim.failures.clear()
    return reply({})


@route("POST", r"/control/model")
def _model(sim: Simulator, request: Request) -> Response:
    body = request.json()
    if body.get("mode") not in MODES:
        return _wrong(f"mode must be one of {', '.join(MODES)}")
    sim.model = body
    return reply({})


@route("POST", r"/control/live")
def _live(sim: Simulator, request: Request) -> Response:
    sim.live |= request.json()
    return reply({})


@route("GET", r"/control/health")
def _health(sim: Simulator, request: Request) -> Response:
    return reply({"status": "ok"})

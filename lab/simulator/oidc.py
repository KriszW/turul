"""A small OpenID provider and per-service OAuth sign-in, with a code or on a page."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from html import escape
from typing import Any
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from .core import SERVICES, USERS, Request, Response, Session, Simulator, Stop, reply, route, text

CLIENT = "turul-lab"
AUDIENCE = "turul"
KEY = ec.generate_private_key(ec.SECP256R1())
KEY_ID = "lab-1"
# As at Google: no sign-in with a code, a secret although every client has it, refresh
# tokens that stay, and answers only to an address on the person's own computer.
BY_PAGE = ("gmail", "gcp")
SECRET = "lab-client-secret"


def access_token(sim: Simulator, user: str, **changes: Any) -> str:
    now = int(sim.clock())
    claims = {
        "iss": f"{sim.base_url}/oidc",
        "aud": AUDIENCE,
        "sub": user,
        "groups": USERS[user]["groups"],
        "iat": now,
        "exp": now + 3600,
    } | changes
    key = changes.pop("key", KEY)
    claims.pop("key", None)
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": KEY_ID})


@route("GET", r"/oidc/\.well-known/openid-configuration")
def discovery(sim: Simulator, request: Request) -> Response:
    issuer = f"{sim.base_url}/oidc"
    return reply(
        {
            "issuer": issuer,
            "jwks_uri": f"{issuer}/keys",
            "token_endpoint": f"{issuer}/token",
            "device_authorization_endpoint": f"{issuer}/device",
        }
    )


@route("GET", r"/oidc/keys")
def keys(sim: Simulator, request: Request) -> Response:
    numbers = KEY.public_key().public_numbers()

    def encode(value: int) -> str:
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).rstrip(b"=").decode()

    key = {"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig", "kid": KEY_ID}
    return reply({"keys": [key | {"x": encode(numbers.x), "y": encode(numbers.y)}]})


def _digest(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _start(sim: Simulator, request: Request, service: str) -> Response:
    if request.form().get("client_id") != CLIENT:
        return reply({"error": "invalid_client"}, 401)
    code = "-".join(secrets.token_hex(2).upper() for _ in range(2))
    device = secrets.token_urlsafe(16)
    sim.devices[device] = {"code": code, "service": service, "user": None}
    page = f"{sim.base_url}/approve"
    return reply(
        {
            "device_code": device,
            "user_code": code,
            "verification_uri": page,
            "verification_uri_complete": f"{page}?user_code={code}",
            "expires_in": 300,
            "interval": 1,
        }
    )


def _exchange(sim: Simulator, request: Request, service: str) -> Response:
    form = request.form()
    if service in BY_PAGE:
        return _exchange_as_google(sim, form, service)
    if form.get("grant_type") == "refresh_token":
        # As at GitHub and GitLab, renewing ends both the refresh token and its access token.
        found = sim.renewals.pop(form.get("refresh_token", ""), None)
        if not found or found["service"] != service or (found["user"], service) in sim.denied:
            return reply({"error": "invalid_grant"}, 400)
        sim.sessions.pop(found["token"], None)
        return _issue(sim, found["user"], service)
    device = sim.devices.get(form.get("device_code", ""))
    if not device or device["service"] != service:
        return reply({"error": "invalid_grant"}, 400)
    if device["user"] is None:
        return reply({"error": "authorization_pending"}, 400)
    if device["user"] == "":
        return reply({"error": "access_denied"}, 400)
    sim.devices.pop(form["device_code"])
    return _issue(sim, device["user"], service)


def _exchange_as_google(sim: Simulator, form: dict[str, str], service: str) -> Response:
    if form.get("client_id") != CLIENT or form.get("client_secret") != SECRET:
        return reply({"error": "invalid_client", "error_description": "Unauthorized"}, 401)
    if form.get("grant_type") == "refresh_token":
        renewed = form.get("refresh_token", "")
        found = sim.renewals.get(renewed)
        if not found or found["service"] != service or (found["user"], service) in sim.denied:
            return reply({"error": "invalid_grant"}, 400)
        return _issue(sim, found["user"], service, renewed)
    code = sim.codes.pop(form.get("code", ""), None)
    proof = {
        "service": service,
        "redirect_uri": form.get("redirect_uri", ""),
        "challenge": _digest(form.get("code_verifier", "")),
    }
    if (
        form.get("grant_type") != "authorization_code"
        or not code
        or not proof.items() <= code.items()
    ):
        return reply({"error": "invalid_grant", "error_description": "Bad Request"}, 400)
    return _issue(sim, code["user"], service)


def _issue(sim: Simulator, user: str, service: str, renewed: str = "") -> Response:
    """``renewed`` is a refresh token that stays as it is, so the answer has no new one."""
    lifetime = int(sim.live.get("token_lifetime", 3600))
    if service == "oidc":
        now = int(sim.clock())
        token = access_token(sim, user, exp=now + lifetime)
    else:
        token = f"sim-{user}-{service}-{secrets.token_hex(8)}"
        sim.sessions[token] = Session(user, service, sim.clock() + lifetime)
    refresh = renewed or f"refresh.{user}.{secrets.token_hex(8)}"
    sim.renewals[refresh] = {"user": user, "service": service, "token": token}
    answer = {"access_token": token, "token_type": "Bearer", "expires_in": lifetime}
    return reply(answer if renewed else answer | {"refresh_token": refresh})


@route("POST", r"/oidc/device")
def oidc_device(sim: Simulator, request: Request) -> Response:
    return _start(sim, request, "oidc")


@route("POST", r"/oidc/token")
def oidc_token(sim: Simulator, request: Request) -> Response:
    return _exchange(sim, request, "oidc")


@route("POST", r"/accounts/([^/]+)/device")
def account_device(sim: Simulator, request: Request, service: str) -> Response:
    if service not in SERVICES:
        raise Stop(404)
    if service in BY_PAGE:
        return reply({"error": "invalid_scope"}, 400)
    return _start(sim, request, service)


@route("POST", r"/accounts/([^/]+)/token")
def account_token(sim: Simulator, request: Request, service: str) -> Response:
    return _exchange(sim, request, service)


def _asks_well(request: Request, service: str) -> None:
    """Google shows an error page of its own when anything about the request is wrong."""
    expected = {
        "client_id": re.escape(CLIENT),
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": r"[A-Za-z0-9_-]{43}",
        "redirect_uri": r"http://127\.0\.0\.1:\d+",
        "scope": ".+",
    }
    if service not in BY_PAGE:
        raise Stop(404)
    if not all(re.fullmatch(form, request.one(name)) for name, form in expected.items()):
        raise Stop(400)


@route("GET", r"/accounts/([^/]+)/page")
def account_page(sim: Simulator, request: Request, service: str) -> Response:
    _asks_well(request, service)
    return _people()


@route("POST", r"/accounts/([^/]+)/page")
def account_agreed(sim: Simulator, request: Request, service: str) -> Response:
    _asks_well(request, service)
    user = request.form().get("user", "")
    if user and user not in USERS:
        raise Stop(400)
    answer = {"error": "access_denied"}
    if user:
        code = secrets.token_urlsafe(16)
        sim.codes[code] = {
            "service": service,
            "user": user,
            "redirect_uri": request.one("redirect_uri"),
            "challenge": request.one("code_challenge"),
        }
        answer = {"code": code, "scope": request.one("scope")}
    query = urlencode({"state": request.one("state")} | answer)
    return Response(302, headers={"Location": f"{request.one('redirect_uri')}/?{query}"})


def _people(field: str = "") -> Response:
    """A page that sends who agreed to its own address."""
    buttons = "".join(
        f'<p><button name="user" value="{user}">Continue as {user}</button></p>' for user in USERS
    )
    return text(
        '<!doctype html><meta charset="utf-8"><title>Lab sign-in</title>'
        "<h1>Lab sign-in</h1><p>These are synthetic people. alice can read everything, "
        "bob cannot read the storefront, eve has no access.</p>"
        f'<form method="post">{field}{buttons}'
        '<p><button name="user" value="">Refuse</button></p></form>',
        kind="text/html; charset=utf-8",
    )


@route("GET", r"/approve")
def approve_page(sim: Simulator, request: Request) -> Response:
    code = escape(request.one("user_code"), quote=True)
    return _people(f'<p><label>Code <input name="user_code" value="{code}"></label></p>')


@route("POST", r"/approve")
def approve(sim: Simulator, request: Request) -> Response:
    form = request.form()
    for device in sim.devices.values():
        if device["code"] == form.get("user_code"):
            user = form.get("user", "")
            if user and user not in USERS:
                raise Stop(400)
            device["user"] = user
            return text("<h1>Done</h1><p>You can close this page.</p>", kind="text/html")
    raise Stop(404)

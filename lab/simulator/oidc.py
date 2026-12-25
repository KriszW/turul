"""A small OpenID provider and per-service OAuth device sign-in."""

from __future__ import annotations

import base64
import secrets
from html import escape
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from .core import SERVICES, USERS, Request, Response, Session, Simulator, Stop, reply, route, text

CLIENT = "turul-lab"
AUDIENCE = "turul"
KEY = ec.generate_private_key(ec.SECP256R1())
KEY_ID = "lab-1"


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


def _issue(sim: Simulator, user: str, service: str) -> Response:
    lifetime = int(sim.live.get("token_lifetime", 3600))
    if service == "oidc":
        now = int(sim.clock())
        token = access_token(sim, user, exp=now + lifetime)
    else:
        token = f"sim-{user}-{service}-{secrets.token_hex(8)}"
        sim.sessions[token] = Session(user, service, sim.clock() + lifetime)
    refresh = f"refresh.{user}.{secrets.token_hex(8)}"
    sim.renewals[refresh] = {"user": user, "service": service, "token": token}
    return reply(
        {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": lifetime,
            "refresh_token": refresh,
        }
    )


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
    return _start(sim, request, service)


@route("POST", r"/accounts/([^/]+)/token")
def account_token(sim: Simulator, request: Request, service: str) -> Response:
    return _exchange(sim, request, service)


@route("GET", r"/approve")
def approve_page(sim: Simulator, request: Request) -> Response:
    code = escape(request.one("user_code"), quote=True)
    buttons = "".join(
        f'<p><button name="user" value="{user}">Continue as {user}</button></p>' for user in USERS
    )
    return text(
        '<!doctype html><meta charset="utf-8"><title>Lab sign-in</title>'
        "<h1>Lab sign-in</h1><p>These are synthetic people. alice can read everything, "
        "bob cannot read the storefront, eve has no access.</p>"
        f'<form method="post" action="/approve"><p><label>Code '
        f'<input name="user_code" value="{code}"></label></p>{buttons}'
        '<p><button name="user" value="">Refuse</button></p></form>',
        kind="text/html; charset=utf-8",
    )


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

"""Who is asking, and which profiles and providers an operator has granted them."""

from __future__ import annotations

import hashlib
import hmac
import json
import ssl
import threading
import time
from pathlib import Path
from typing import Any, Literal

import httpx
import jwt
from pydantic import Field, model_validator

from .contracts import Contract, Slug
from .errors import Denied, Unauthenticated, Unavailable
from .settings import Settings
from .workspace import parse, read_yaml

ALGORITHMS = ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256", "EdDSA")
LOCAL_ISSUER = "turul:local"


class Principal(Contract):
    issuer: str
    audience: str
    subject: str
    groups: frozenset[str] = frozenset()
    method: Literal["oidc", "token"]

    @property
    def owner(self) -> str:
        """Storage key. Equal subjects from different identity domains never collide."""
        identity = json.dumps([self.issuer, self.audience, self.subject])
        return "v1:" + hashlib.sha256(identity.encode()).hexdigest()


class Grant(Contract):
    subject: str | None = Field(default=None, min_length=1, max_length=256)
    group: str | None = Field(default=None, min_length=1, max_length=256)
    token_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    profiles: list[Slug] = Field(default_factory=list)
    providers: list[Slug] = Field(default_factory=list)

    @model_validator(mode="after")
    def _target(self) -> Grant:
        if bool(self.subject) == bool(self.group):
            raise ValueError("a grant names either a subject or a group")
        if self.token_sha256 and not self.subject:
            raise ValueError("a local token belongs to a subject")
        return self


class GrantFile(Contract):
    version: Literal[1]
    grants: list[Grant]


class Access(Contract):
    profiles: frozenset[str]
    providers: frozenset[str]


class Grants:
    """Operator-managed grants, re-read on every decision so revocation is immediate."""

    def __init__(self, path: Path):
        self._path = path

    def load(self) -> GrantFile:
        try:
            return parse(GrantFile, read_yaml(self._path), self._path.name)
        except OSError:
            raise Unavailable("grants cannot be read, so access is unknown") from None

    def access(self, principal: Principal) -> Access:
        profiles: set[str] = set()
        providers: set[str] = set()
        for grant in self.load().grants:
            if grant.subject == principal.subject or (
                grant.group and grant.group in principal.groups
            ):
                profiles.update(grant.profiles)
                providers.update(grant.providers)
        return Access(profiles=frozenset(profiles), providers=frozenset(providers))

    def local(self, token: str) -> Principal | None:
        digest = hashlib.sha256(token.encode()).hexdigest()
        found = None
        for grant in self.load().grants:
            if grant.token_sha256 and hmac.compare_digest(grant.token_sha256, digest):
                found = grant.subject
        if found is None:
            return None
        return Principal(issuer=LOCAL_ISSUER, audience="turul", subject=found, method="token")


class Oidc:
    """Verify access tokens against the issuer's published keys."""

    def __init__(self, settings: Settings, verify: ssl.SSLContext | bool, client=None):
        assert settings.oidc_issuer and settings.oidc_audience
        self._issuer = settings.oidc_issuer
        self._audience = settings.oidc_audience
        self._settings = settings
        self._client = client or httpx.Client(
            trust_env=False, follow_redirects=False, verify=verify, timeout=10
        )
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched = 0.0
        self._lock = threading.Lock()

    def _fetch(self) -> None:
        try:
            discovery = self._client.get(
                self._issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
            discovery.raise_for_status()
            document = discovery.json()
            if document.get("issuer") != self._issuer:
                raise Unavailable("the identity provider reports a different issuer")
            jwks_uri = document["jwks_uri"]
            self._settings.check_origin(jwks_uri)
            answer = self._client.get(jwks_uri)
            answer.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(answer.json()).keys
        except (httpx.HTTPError, ValueError, KeyError, TypeError, jwt.PyJWTError):
            raise Unavailable("the identity provider cannot be reached") from None
        self._keys = {key.key_id: key for key in keys if key.key_id}
        self._fetched = time.monotonic()

    def _key(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            age = time.monotonic() - self._fetched
            stale = not self._fetched or age > 3600
            if stale or (kid not in self._keys and age > 10):
                self._fetch()
            if kid not in self._keys:
                raise Unauthenticated("the access token is signed by an unknown key")
            return self._keys[kid]

    def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGORITHMS or not isinstance(header.get("kid"), str):
                raise Unauthenticated("the access token is not acceptable")
            claims: dict[str, Any] = jwt.decode(
                token,
                self._key(header["kid"]),
                algorithms=[header["alg"]],
                audience=self._audience,
                issuer=self._issuer,
                leeway=30,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            raise Unauthenticated("the access token is invalid or expired") from None
        groups = claims.get("groups", [])
        return Principal(
            issuer=self._issuer,
            audience=self._audience,
            subject=str(claims["sub"]),
            groups=frozenset(g for g in groups if isinstance(g, str))
            if isinstance(groups, list)
            else frozenset(),
            method="oidc",
        )


class Authenticator:
    def __init__(self, settings: Settings, grants: Grants, oidc: Oidc | None):
        self._settings = settings
        self._grants = grants
        self._oidc = oidc

    def __call__(self, header: str | None) -> Principal:
        scheme, _, token = (header or "").partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 16_000:
            raise Unauthenticated("sign in first")
        if self._oidc:
            return self._oidc.verify(token)
        if self._settings.production:
            raise Unauthenticated("sign in first")
        principal = self._grants.local(token)
        if principal is None:
            raise Unauthenticated("the access token is invalid or expired")
        return principal


def authorize(access: Access, profile: str, providers: list[str]) -> None:
    """Both the profile and every provider it reads must be granted."""
    if profile not in access.profiles:
        raise Denied("this profile is not granted to you", "profile_denied")
    if not set(providers) <= access.providers:
        raise Denied("this profile reads a provider that is not granted to you", "provider_denied")

"""Process settings and the guards that apply only to production."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, model_validator

from .contracts import Contract
from .errors import Invalid


def origin(url: str) -> str:
    """Normalize a URL to scheme://host[:port], rejecting anything ambiguous."""
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username:
        raise Invalid("an endpoint must be a plain http(s) URL without credentials")
    default = {"https": 443, "http": 80}[parts.scheme]
    port = parts.port or default
    host = parts.hostname.lower()
    return f"{parts.scheme}://{host}" + ("" if port == default else f":{port}")


def is_loopback(url: str) -> bool:
    return urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def secret(env: Mapping[str, str], name: str) -> str | None:
    """A value from the environment, or from the file that ``<name>_FILE`` points at."""
    if not (path := env.get(f"{name}_FILE")):
        return env.get(name) or None
    if env.get(name):
        raise Invalid(f"set either {name} or {name}_FILE")
    try:
        value = Path(path).read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise Invalid(f"the file in {name}_FILE cannot be read") from None
    if not value:
        raise Invalid(f"the file in {name}_FILE is empty")
    return value


def need(env: Mapping[str, str], name: str) -> str:
    if value := secret(env, name):
        return value
    raise Invalid(f"{name} is not set")


def key_file(folder: Path | None, variable: str, name: str, what: str) -> str:
    """A secret that the operator supplies as a file with this name, such as a mounted one."""
    if folder is None:
        raise Invalid(f"{what} is needed, but {variable} is not set")
    try:
        value = (folder / name).read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise Invalid(f"{what} is needed, but {variable} has no readable file '{name}'") from None
    if not value or any(char.isspace() for char in value):
        raise Invalid(f"{what} is empty or malformed in {variable}")
    return value


class Settings(Contract):
    mode: Literal["development", "production"] = "development"
    postgres: SecretStr
    mongo: SecretStr
    context: Path
    grants: Path
    secrets: Path | None = None
    sign_in_secrets: Path | None = None
    vault_key: Path | None = None
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_client_id: str | None = None
    oidc_scope: str = "openid profile offline_access"
    allowed_origins: frozenset[str] = Field(default_factory=frozenset)
    ca_file: Path | None = None
    proxy: str | None = None
    copilot_runtime: Path | None = None
    copilot_isolated: bool = False
    p4_path: str = "p4"
    retention_days: int = Field(default=14, ge=1, le=365)
    lease_seconds: int = Field(default=900, ge=5, le=7200)
    worker_jobs: int = Field(default=4, ge=1, le=32)

    @property
    def production(self) -> bool:
        return self.mode == "production"

    @model_validator(mode="after")
    def _consistent(self) -> Settings:
        if self.oidc_issuer and not self.oidc_audience:
            raise ValueError("TURUL_OIDC_AUDIENCE is required with TURUL_OIDC_ISSUER")
        if self.production:
            if not self.oidc_issuer:
                raise ValueError("production requires OIDC sign-in")
            if not self.oidc_issuer.startswith("https://"):
                raise ValueError("production requires an HTTPS issuer")
            if not self.vault_key:
                raise ValueError("production requires TURUL_VAULT_KEY_FILE")
            if not self.allowed_origins:
                raise ValueError("production requires TURUL_ALLOWED_ORIGINS")
        return self

    def check_origin(self, url: str) -> str:
        """Return the origin if Turul may call it. This is a guard, not a firewall."""
        value = origin(url)
        if self.production:
            if not value.startswith("https://"):
                raise Invalid(f"{value} is not HTTPS, which TURUL_ALLOWED_ORIGINS requires")
            if value not in self.allowed_origins:
                raise Invalid(f"{value} is not in TURUL_ALLOWED_ORIGINS")
        elif value.startswith("http://") and not is_loopback(value):
            raise Invalid("plain HTTP endpoints are limited to loopback")
        return value

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        names = {
            "mode": "TURUL_MODE",
            "context": "TURUL_CONTEXT",
            "grants": "TURUL_GRANTS",
            "secrets": "TURUL_SECRETS",
            "sign_in_secrets": "TURUL_SIGN_IN_SECRETS",
            "vault_key": "TURUL_VAULT_KEY_FILE",
            "oidc_issuer": "TURUL_OIDC_ISSUER",
            "oidc_audience": "TURUL_OIDC_AUDIENCE",
            "oidc_client_id": "TURUL_OIDC_CLIENT_ID",
            "oidc_scope": "TURUL_OIDC_SCOPE",
            "ca_file": "TURUL_CA_FILE",
            "proxy": "TURUL_PROXY",
            "copilot_runtime": "TURUL_COPILOT_RUNTIME",
            "copilot_isolated": "TURUL_COPILOT_ISOLATED",
            "p4_path": "TURUL_P4_PATH",
            "retention_days": "TURUL_RETENTION_DAYS",
            "lease_seconds": "TURUL_LEASE_SECONDS",
            "worker_jobs": "TURUL_WORKER_JOBS",
        }
        values: dict[str, object] = {
            field: env[name] for field, name in names.items() if env.get(name)
        }
        values["postgres"] = need(env, "TURUL_POSTGRES")
        values["mongo"] = need(env, "TURUL_MONGO")
        if env.get("TURUL_PROXY"):
            try:
                values["proxy"] = origin(env["TURUL_PROXY"])
            except (Invalid, ValueError):
                raise Invalid("TURUL_PROXY is an address such as http://egress:3128") from None
        if env.get("TURUL_ALLOWED_ORIGINS"):
            values["allowed_origins"] = frozenset(
                origin(item.strip())
                for item in env["TURUL_ALLOWED_ORIGINS"].split(",")
                if item.strip()
            )
        try:
            return cls.model_validate(values)
        except ValidationError as error:
            first = error.errors(include_input=False, include_url=False)[0]
            where = names.get(str(first["loc"][0]), "settings") if first["loc"] else "settings"
            if first["type"] == "missing":
                raise Invalid(f"{where} is not set") from None
            raise Invalid(f"{where}: {first['msg']}") from None

"""Operator-approved context definitions and separate, revocable user grants."""

import hashlib
import hmac
import json
import os
import re
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import jwt
import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from turul.providers.sdk import Snapshot, configure
from turul.transport import tls

Name = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError("Duplicate context key")
        return result


def _definition(file: Path, directory: Path):
    if not file.resolve().is_relative_to(directory.resolve()):
        raise ValueError("External context definition")
    loader = _Loader(file.read_text(encoding="utf-8"))
    try:
        data = loader.get_single_data()
    finally:
        loader.dispose()
    if not isinstance(data, dict):
        raise TypeError("Context definition must be a mapping")
    return data


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Source(Strict):
    kind: Name
    endpoint: str
    options: dict[str, Any] = {}
    revision: str = "HEAD"

    @model_validator(mode="after")
    def validate_location(self):
        if self.kind == "local-git":
            if not Path(self.endpoint).is_absolute():
                raise ValueError("Local repositories require absolute paths")
        else:
            url = urlsplit(self.endpoint)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
            ):
                raise ValueError("Expected a credential-free HTTPS endpoint")
        if re.search(
            r'"(?:password|secret|token|authorization|api[_-]?key)"\s*:',
            json.dumps(self.options),
            re.IGNORECASE,
        ):
            raise ValueError("Credentials belong in private account grants")
        return self


class Model(Strict):
    provider: Literal["anthropic", "copilot"]
    model: str = Field(min_length=1, max_length=128)


class Profile(Strict):
    primary: Name
    related: list[Name] = []
    context: list[Name] = []
    reviewers: list[Name] = []
    verifier: Name | None = None

    @property
    def sources(self):
        return [self.primary, *self.related, *self.context]


class Context(Strict):
    version: Literal[1]
    providers: dict[Name, Source]
    profiles: dict[Name, Profile]
    models: dict[Name, Model] = {}

    @model_validator(mode="after")
    def validate_links(self):
        repositories = set()
        for name, provider in self.providers.items():
            if provider.kind == "local-git":
                if provider.options:
                    raise ValueError("Local Git takes no options")
                repositories.add(name)
            else:
                _, _, capability = configure(provider.kind, provider.options)
                if capability is Snapshot:
                    repositories.add(name)
        for p in self.profiles.values():
            if len(set(p.sources)) != len(p.sources) or set(p.sources) - self.providers.keys():
                raise ValueError("Unknown or duplicate context reference")
            if not repositories.issuperset([p.primary, *p.related]) or repositories.intersection(
                p.context
            ):
                raise ValueError("Wrong provider capability for profile")
            if len(set(p.reviewers)) != len(p.reviewers):
                raise ValueError("Duplicate reviewer")
            if set(p.reviewers) - self.models.keys() or (
                p.verifier and p.verifier not in self.models
            ):
                raise ValueError("Unknown model")
            if bool(p.reviewers) != bool(p.verifier):
                raise ValueError("AI review requires review and verification passes")
        return self

    @property
    def revision(self):
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()

    @classmethod
    def load(cls, directory: Path):
        data = _definition(directory / "turul.yaml", directory)
        for group in ("providers", "profiles", "models"):
            entries = data.setdefault(group, {})
            for file in sorted((directory / group).rglob("*.yaml")):
                if file.stem in entries:
                    raise ValueError("Duplicate definition")
                entries[file.stem] = _definition(file, directory)
        return cls.model_validate(data)


class Denied(Exception):
    pass


class Grant(Strict):
    profiles: list[Name] = Field(min_length=1)
    providers: dict[Name, SecretStr]
    models: dict[Name, SecretStr] = {}
    key_hash: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class Access(Strict):
    accounts: dict[str, Grant]
    issuer: str | None = None
    audience: str | None = None
    jwks: str | None = None

    @model_validator(mode="after")
    def unique_accounts(self):
        keys = [g.key_hash for g in self.accounts.values() if g.key_hash]
        if len(keys) != len(set(keys)):
            raise ValueError("Each account requires its own key")
        return self

    @classmethod
    def load(cls, file: Path):
        return cls.model_validate_json(file.read_bytes())

    @cached_property
    def keys(self):
        if not self.jwks or not self.jwks.startswith("https://"):
            raise Denied
        return jwt.PyJWKClient(self.jwks, timeout=5, ssl_context=tls())

    def identify(self, bearer: str) -> tuple[str, int | None]:
        if self.issuer or self.jwks or self.audience:
            if not (self.issuer and self.audience and self.jwks):
                raise Denied
            try:
                key = self.keys.get_signing_key_from_jwt(bearer)
                data = jwt.decode(
                    bearer,
                    key.key,
                    algorithms=["RS256"],
                    issuer=self.issuer,
                    audience=self.audience,
                    options={"require": ["exp", "sub", "iat"]},
                )
                if data["sub"] in self.accounts:
                    return data["sub"], int(data["exp"])
            except (jwt.PyJWTError, ValueError, TypeError, OSError, KeyError) as exc:
                raise Denied from exc
        elif bearer:
            digest = hashlib.sha256(bearer.encode()).hexdigest()
            for sub, grant in self.accounts.items():
                if grant.key_hash and hmac.compare_digest(digest, grant.key_hash):
                    return sub, None
        raise Denied

    def authorize(self, sub: str, config: Context, name: str) -> Grant:
        grant, p = self.accounts.get(sub), config.profiles.get(name)
        if not grant or not p or name not in grant.profiles:
            raise Denied
        for source in p.sources:
            if source not in grant.providers:
                raise Denied
            if (
                config.providers[source].kind != "local-git"
                and not grant.providers[source].get_secret_value()
            ):
                raise Denied
        for model in [*p.reviewers, p.verifier]:
            if model and (model not in grant.models or not grant.models[model].get_secret_value()):
                raise Denied
        return grant


def settings():
    return (
        Context.load(Path(os.environ["TURUL_CONTEXT"])),
        Access.load(Path(os.environ["TURUL_GRANTS"])),
    )

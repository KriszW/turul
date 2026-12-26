"""Linked provider and model accounts, opened only for the person who linked them."""

from __future__ import annotations

import json
import ssl
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import SecretStr

from .contracts import Account, AccountSignIn, BearerCredential, Credential
from .errors import Denied, Invalid, NotFound, Refused, Unavailable
from .identity import Principal
from .settings import Settings, key_file
from .storage import Database
from .vault import Vault
from .web import http_client
from .workspace import Context, SignInFile

EARLY = timedelta(minutes=2)
# What GitHub, GitLab and Entra answer when only the person can sign in again.
ENDED = frozenset(
    {
        "invalid_grant",
        "bad_refresh_token",
        "interaction_required",
        "login_required",
        "consent_required",
    }
)


class _Ended(Exception):
    """The refresh token will never work again."""


def client_secrets(settings: Settings, context: Context) -> dict[str, str]:
    """The secrets of the applications that need one, by the name of the provider."""
    return {
        name: key_file(
            settings.sign_in_secrets,
            "TURUL_SIGN_IN_SECRETS",
            name,
            f"the client secret for the sign-in of '{name}'",
        )
        for name, definition in context.providers.items()
        if definition.sign_in and definition.sign_in.needs_secret
    }


class Accounts:
    def __init__(
        self,
        database: Database,
        vault: Vault,
        check_origin: Callable[[str], str],
        verify: ssl.SSLContext | bool = True,
        client: httpx.Client | None = None,
        secrets: Mapping[str, str] | None = None,
    ):
        self._database = database
        self._vault = vault
        self._check_origin = check_origin
        self._client = client or http_client(verify, 15)
        self._secrets = secrets or {}

    def derive(self, purpose: str) -> list[bytes]:
        """Keys for something else than accounts, the current one first."""
        return self._vault.derive(purpose)

    def describe(self, principal: Principal, context: Context, names: list[str]) -> list[Account]:
        """The accounts a person needs. ``names`` must already be granted to them."""
        linked = self._database.accounts(principal.owner)
        found = []
        for name in names:
            if definition := context.providers.get(name):
                kind, purpose = definition.kind, "provider"
                sign_in = self._offered(name, definition.sign_in)
                accepts = list(definition.adapter.accepts)
            else:
                model = context.models[name]
                kind, purpose, sign_in = model.sdk, "model", None
                accepts = ["bearer"] if model.credential == "user" else []
            if accepts:
                row = linked.get(name)
                found.append(
                    Account(
                        name=name,
                        kind=kind,
                        purpose=purpose,
                        accepts=accepts,
                        linked=row is not None,
                        expires_at=row["expires_at"] if row else None,
                        renewable=bool(row and row["renewable"]),
                        sign_in=sign_in,
                    )
                )
        return found

    def _offered(self, name: str, sign_in: SignInFile | None) -> AccountSignIn | None:
        if sign_in is None:
            return None
        return AccountSignIn(
            **sign_in.model_dump(exclude={"needs_secret"}), client_secret=self._secrets.get(name)
        )

    def link(self, principal: Principal, context: Context, name: str, value: Credential) -> None:
        definition = context.providers.get(name)
        if definition:
            accepts = definition.adapter.accepts
            sign_in = definition.sign_in
        elif name in context.models and context.models[name].credential == "user":
            accepts, sign_in = ("bearer",), None
        else:
            raise NotFound("no such account")
        if value.kind not in accepts:
            raise Invalid(f"'{name}' accepts {' or '.join(accepts) or 'no'} credentials")
        if value.expires_at and value.expires_at <= datetime.now(UTC):
            raise Invalid("this credential has already expired")
        renewable = bool(isinstance(value, BearerCredential) and value.refresh_token and sign_in)
        sealed = self._vault.seal(principal.owner, name, value)
        self._database.put_account(principal.owner, name, sealed, value.expires_at, renewable)

    def unlink(self, principal: Principal, name: str) -> None:
        if not self._database.drop_account(principal.owner, name):
            raise NotFound("this account is not linked")

    def open(self, owner: str, name: str, sign_in: SignInFile | None = None) -> Credential:
        """Decrypt a credential, renewing it first when it is about to expire."""
        row = self._database.account(owner, name)
        if row is None:
            raise Denied(f"link an account for '{name}' first", "account_not_linked")
        soon = datetime.now(UTC) + EARLY
        if row["expires_at"] is None or row["expires_at"] > soon:
            return self._vault.open(owner, name, row["sealed"])
        if not (row["renewable"] and sign_in):
            if row["expires_at"] > datetime.now(UTC):
                return self._vault.open(owner, name, row["sealed"])
            raise Denied(f"the account linked for '{name}' has expired", "account_expired")
        return self._exchange(
            owner,
            name,
            sign_in,
            lambda row, _: row["expires_at"] is not None and row["expires_at"] <= soon,
        )

    def replace(
        self, owner: str, name: str, sign_in: SignInFile | None, refused: Credential
    ) -> Credential:
        """Exchange a credential that the provider refused before it was due to expire."""
        row = self._database.account(owner, name)
        if not (row and row["renewable"] and sign_in):
            raise Refused
        return self._exchange(owner, name, sign_in, lambda _, held: held == refused)

    def _exchange(
        self,
        owner: str,
        name: str,
        sign_in: SignInFile,
        is_due: Callable[[dict[str, Any], Credential], bool],
    ) -> Credential:
        with self._database.locked_accounts(owner) as locked:
            if not (row := locked.rows.get(name)):
                raise Denied(f"link an account for '{name}' first", "account_not_linked")
            current = self._vault.open(owner, name, row["sealed"])
            if not is_due(row, current):
                return current
            if not (row["renewable"] and isinstance(current, BearerCredential)):
                raise Denied(f"the account linked for '{name}' has expired", "account_expired")
            # One sign-in can serve several accounts, and renewing it ends the tokens of all.
            shared = [
                other
                for other, held in locked.rows.items()
                if other == name or self._shares(owner, other, held, current)
            ]
            try:
                renewed = self._renew(name, current, sign_in)
            except _Ended:
                renewed = None
            for other in shared:
                if renewed is None:
                    locked.end(other)
                else:
                    sealed = self._vault.seal(owner, other, renewed)
                    locked.replace(other, sealed, renewed.expires_at, bool(renewed.refresh_token))
        if renewed is None:
            raise Denied(f"sign in to '{name}' again", "account_expired")
        return renewed

    def _shares(self, owner: str, name: str, row: dict[str, Any], used: BearerCredential) -> bool:
        if not row["renewable"]:
            return False
        try:
            held = self._vault.open(owner, name, row["sealed"])
        except Denied:
            return False
        return isinstance(held, BearerCredential) and held.refresh_token == used.refresh_token

    def _renew(self, name: str, current: BearerCredential, sign_in: SignInFile) -> BearerCredential:
        assert current.refresh_token
        self._check_origin(sign_in.token_url)
        form = {
            "grant_type": "refresh_token",
            "refresh_token": current.refresh_token.get_secret_value(),
            "client_id": sign_in.client_id,
        }
        if secret := self._secrets.get(name):
            form["client_secret"] = secret
        try:
            answer = self._client.post(
                sign_in.token_url, data=form, headers={"Accept": "application/json"}
            )
            if answer.status_code >= 500 or answer.status_code == 429:
                raise Unavailable(f"the sign-in service for '{name}' is not available")
            body = answer.json()
        except (httpx.HTTPError, json.JSONDecodeError, UnicodeDecodeError):
            raise Unavailable(f"the sign-in service for '{name}' is not available") from None
        body = body if isinstance(body, dict) else {}
        if str(body.get("error")) in ENDED:
            raise _Ended
        token = body.get("access_token")
        if answer.status_code != 200 or not isinstance(token, str) or not token:
            raise Unavailable(f"the sign-in service for '{name}' did not renew the account")
        lifetime = body.get("expires_in")
        expires = None
        if isinstance(lifetime, int | float) and lifetime > 0:
            expires = datetime.now(UTC) + timedelta(seconds=lifetime)
        fresh = body.get("refresh_token")
        return BearerCredential(
            token=SecretStr(token),
            refresh_token=SecretStr(fresh) if isinstance(fresh, str) else current.refresh_token,
            expires_at=expires,
        )

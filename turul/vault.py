"""Encryption for linked accounts. The database never holds a usable credential."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr, TypeAdapter

from .contracts import Credential
from .errors import Denied, Invalid

_CREDENTIAL: TypeAdapter[Credential] = TypeAdapter(Credential)


def new_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def reveal(credential: Credential) -> dict:
    """Serialize a credential with its secrets, for encryption only."""
    values = {}
    for name in type(credential).model_fields:
        value = getattr(credential, name)
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        elif hasattr(value, "isoformat"):
            value = value.isoformat()
        values[name] = value
    return values


class Vault:
    """AES-256-GCM bound to the owner and account name.

    The key file holds one base64 key per line. The first encrypts and all
    decrypt, so prepending a key rotates without downtime.
    """

    def __init__(self, keys: list[bytes]):
        if not keys or any(len(key) != 32 for key in keys):
            raise Invalid("the vault key file needs base64 encoded 32-byte keys, one per line")
        self._raw = tuple(keys)
        self._keys = {hashlib.sha256(key).digest()[:4]: AESGCM(key) for key in keys}
        self._current = hashlib.sha256(keys[0]).digest()[:4]

    @classmethod
    def from_file(cls, path: Path) -> Vault:
        try:
            lines = path.read_text("ascii").split()
            return cls([base64.b64decode(line, validate=True) for line in lines])
        except (OSError, ValueError):
            raise Invalid("the vault key file cannot be read") from None

    def derive(self, purpose: str) -> list[bytes]:
        """A key for something else than accounts, from every vault key, the current one first."""
        return [hmac.new(key, purpose.encode(), hashlib.sha256).digest() for key in self._raw]

    @staticmethod
    def _bind(owner: str, name: str) -> bytes:
        return f"turul-account\0{owner}\0{name}".encode()

    def seal(self, owner: str, name: str, credential: Credential) -> bytes:
        nonce = os.urandom(12)
        plain = json.dumps(reveal(credential)).encode()
        cipher = self._keys[self._current].encrypt(nonce, plain, self._bind(owner, name))
        return self._current + nonce + cipher

    def open(self, owner: str, name: str, sealed: bytes) -> Credential:
        key = self._keys.get(bytes(sealed[:4]))
        if key is None:
            raise Denied(f"link the account '{name}' again", "account_unreadable")
        try:
            plain = key.decrypt(bytes(sealed[4:16]), bytes(sealed[16:]), self._bind(owner, name))
        except InvalidTag:
            raise Denied(f"link the account '{name}' again", "account_unreadable") from None
        return _CREDENTIAL.validate_json(plain)

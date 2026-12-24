"""Initialize a private, loopback-only development installation once."""

import hashlib
import json
import secrets
from pathlib import Path


def initialize(root: Path):
    state = root / ".turul-state"
    state.mkdir(mode=0o700, exist_ok=False)
    token = secrets.token_urlsafe(32)
    grant = {
        "profiles": ["default"],
        "providers": {"app": ""},
        "key_hash": hashlib.sha256(token.encode()).hexdigest(),
    }
    for name, data in {
        "grants.json": json.dumps({"accounts": {"local": grant}}),
        "token": token,
        "compose.env": f"PG_PASSWORD={secrets.token_hex(32)}\nMONGO_PASSWORD={secrets.token_hex(32)}\n",
    }.items():
        path = state / name
        path.touch(mode=0o600, exist_ok=False)
        path.write_text(data, encoding="utf-8")
    # The container runs with a different UID. Only this file is mounted,
    # and the containing directory remains private on the host.
    (state / "grants.json").chmod(0o644)


if __name__ == "__main__":
    initialize(Path.cwd())

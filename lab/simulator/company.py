"""What the simulated systems know, from ``lab/company.yaml``."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

COMPANY = Path(__file__).parent.parent / "company.yaml"

# Synthetic canaries. None of these may ever reach a model.
CANARIES = {
    "email": "canary.person@customer.example",
    "phone": "+36 30 555 0199",
    "secret": "ghp_canarycanarycanarycanarycanary0123",
    "ip": "203.0.113.77",
}


@dataclass(frozen=True)
class Human:
    name: str = "Test Person"
    login: str = "test"
    mail: str = "test@shop.example"


def load_company(path: Path = COMPANY) -> dict[str, Any]:
    text = path.read_text("utf-8")
    for name, value in CANARIES.items():
        text = text.replace(f"{{{name}}}", value)
    found = yaml.safe_load(text)
    found["people"] = {key: Human(**value) for key, value in found["people"].items()}
    return found


def stamp(clock: float, ago: float) -> datetime:
    """A time some days ago. It stays the same for an hour, so that pages fit together."""
    return datetime.fromtimestamp(clock // 3600 * 3600 - ago * 86400, UTC)


def words(value: Any) -> set[str]:
    return set(re.findall(r"\w+", json.dumps(value, ensure_ascii=False).casefold()))


def begins(value: Any, word: str) -> bool:
    """Whether a text has a word that begins like this, as ``word*`` means in a query."""
    return any(item.startswith(word.casefold()) for item in words(value))

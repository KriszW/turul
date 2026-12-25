"""Source adapters by file extension. Register a new language by adding its walker."""

from __future__ import annotations

import json
import re

from ..model import FileGraph, frozen
from .base import Walker
from .csharp import CSharp
from .go import Go
from .java import Java
from .python import Python
from .typescript import JavaScript, Tsx, TypeScript

WALKERS: dict[str, type[Walker]] = {
    extension: walker
    for walker in (CSharp, TypeScript, Tsx, JavaScript, Python, Java, Go)
    for extension in walker.extensions
}
LANGUAGES = sorted({walker.language for walker in WALKERS.values()})
MANIFESTS = ("go.mod", "package.json")


def walker_for(path: str) -> type[Walker] | None:
    return WALKERS.get("." + path.rsplit(".", 1)[-1].lower()) if "." in path else None


def is_manifest(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in MANIFESTS and "node_modules/" not in path


def read_manifest(path: str, data: bytes) -> dict[str, str]:
    """Package identities that let other repositories refer to this one."""
    folder = path.rpartition("/")[0]
    text = data.decode("utf-8", "replace")
    if path.endswith("go.mod"):
        found = re.search(r"^module\s+(\S+)", text, re.M)
        return {f"go:{folder}": found.group(1)} if found else {}
    try:
        name = json.loads(text).get("name")
    except (json.JSONDecodeError, AttributeError, RecursionError):
        return {}
    return {f"npm:{folder}": name} if isinstance(name, str) and name else {}


def parse_file(path: str, data: bytes, settings: dict[str, str]) -> FileGraph:
    walker = walker_for(path)
    assert walker
    try:
        found = walker(path, data, settings).run()
    except RecursionError:
        # Hostile or generated nesting. The caller treats the file as unparsed.
        return FileGraph(path, walker.language, "", broken=True)
    for entity in found.entities:
        entity.type, entity.handler = frozen(entity.type), frozen(entity.handler)
    for item in found.references:
        item.receiver, item.payload = frozen(item.receiver), frozen(item.payload)
        item.text = frozen(item.text)
    return found

"""Linking: what each reference means, inside one source and across sources.

A ``World`` is one revision of every reviewed source. Comparing worlds answers
"what breaks if this half of the change is deployed first?".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

from . import conventions as c
from .conventions import plain
from .model import Entity, Expr, FileGraph, Parameter, Reference, Text

Quality = Literal["exact", "declared", "inferred"]
ORDER: tuple[Quality, ...] = ("exact", "declared", "inferred")
DEPTH = 12
# Members every object has, or that a compiler or runtime adds.
IMPLICIT = {
    *("tostring", "equals", "gethashcode", "gettype", "hashcode", "getclass", "constructor"),
    *("hasownproperty", "valueof", "values", "ordinal", "name", "value", "compareto", "clone"),
    *("deconstruct", "memberwiseclone", "referenceequals", "prototype", "call", "apply", "bind"),
    *("length", "wait", "notify", "notifyall", "hasflag", "dispose", "mro", "finalize"),
}
IMPLICIT_THIS = {"csharp", "java"}


def weaker(a: Quality, b: Quality) -> Quality:
    return max(a, b, key=ORDER.index)


class SourceGraph:
    """Every fact extracted from one source at one revision."""

    def __init__(
        self,
        source: str,
        revision: str,
        files: Mapping[str, FileGraph],
        settings: Mapping[str, str] | None = None,
    ):
        self.source = source
        self.revision = revision
        self.files = dict(files)
        self.settings = dict(settings or {})
        self.entities: dict[str, Entity] = {}
        self.members: dict[str, dict[str, list[Entity]]] = defaultdict(lambda: defaultdict(list))
        self.modules: dict[str, dict[str, list[Entity]]] = defaultdict(lambda: defaultdict(list))
        self.module_files: dict[str, list[FileGraph]] = defaultdict(list)
        self.globals: list[str] = []
        self.references: list[Reference] = []
        self.extensions: set[str] = set()
        for path in sorted(self.files):
            self._add(self.files[path])

    def _add(self, file: FileGraph) -> None:
        self.globals += file.globals
        self.module_files[file.module].append(file)
        renamed: dict[str, str] = {}
        for entity in file.entities:
            known = self.entities.get(entity.key)
            if known and entity.kind == "type":
                # Parsed files are shared between revisions, so merge into a copy.
                merged = replace(
                    known,
                    bases=list(dict.fromkeys(known.bases + entity.bases)),
                    traits=known.traits | entity.traits,
                    open=known.open or entity.open,
                )
                self._index(known, merged)
                continue
            if known:
                renamed[entity.key] = f"{entity.key}@{file.path}"
                entity = replace(entity, key=renamed[entity.key])
            self.entities[entity.key] = entity
            if entity.container:
                container = renamed.get(entity.container, entity.container)
                self.members[container][entity.name].append(entity)
            elif entity.kind != "module":
                self.modules[entity.key.split("::", 1)[0]][entity.name].append(entity)
            if "extension" in entity.traits:
                self.extensions.add(entity.name)
        for reference in file.references:
            if reference.origin in renamed:
                reference = replace(reference, origin=renamed[reference.origin])
            self.references.append(reference)

    def _index(self, old: Entity, new: Entity) -> None:
        self.entities[new.key] = new
        group = (
            self.members[new.container]
            if new.container
            else self.modules[new.key.split("::", 1)[0]]
        )[new.name]
        group[group.index(old)] = new

    def enclosing(self, key: str, *kinds: str) -> Entity | None:
        """The nearest entity of a kind that contains ``key``, including itself."""
        for _ in range(DEPTH):
            entity = self.entities.get(key)
            if entity is None or entity.kind in kinds:
                return entity
            key = entity.container
        return None

    def is_test(self, key: str) -> bool:
        for _ in range(DEPTH):
            entity = self.entities.get(key)
            if entity is None:
                return False
            if "test" in entity.traits or _test_path(entity.path):
                return True
            key = entity.container
        return False


def _test_path(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1].rsplit(".", 1)[0]
    return (
        any(part in ("test", "tests", "__tests__", "spec", "specs") for part in parts[:-1])
        or name.startswith("test_")
        or name.endswith(("_test", ".test", ".spec", "tests"))
    )


@dataclass(frozen=True, slots=True)
class Hit:
    """What an expression designates: an entity, a module or an untyped message."""

    source: str
    entity: str | None = None
    module: str | None = None
    message: str | None = None
    boxed: bool = False
    quality: Quality = "exact"


@dataclass(frozen=True, slots=True)
class Resolution:
    status: Literal["resolved", "missing", "unknown"]
    source: str = ""
    targets: tuple[str, ...] = ()
    quality: Quality = "exact"
    # For a missing member: the type that was searched.
    within: str | None = None


UNRESOLVED = Resolution("unknown")


@dataclass(slots=True)
class ShapeField:
    name: str
    value_class: str
    explicit: bool
    optional: bool
    entity: Entity


@dataclass(slots=True)
class Shape:
    source: str
    entity: Entity
    fields: dict[str, ShapeField]
    complete: bool


@dataclass(slots=True)
class Site:
    """A reference together with the source it lives in."""

    source: str
    reference: Reference


@dataclass(slots=True)
class FieldRead:
    name: str
    site: Site | None
    entity: Entity | None = None


@dataclass(slots=True)
class Topic:
    name: str
    publishers: list[Site] = field(default_factory=list)
    subscribers: list[Site] = field(default_factory=list)


class World:
    def __init__(self, graphs: Iterable[SourceGraph]):
        self.graphs = {graph.source: graph for graph in graphs}
        self._evaluated: dict[tuple, Hit | None] = {}
        self._packages: dict[str, tuple[str, str]] = {}
        self._module_sources: dict[str, set[str]] = defaultdict(set)
        for graph in self.graphs.values():
            for module in graph.modules:
                self._module_sources[module].add(graph.source)
            for key, name in graph.settings.items():
                if key.startswith("npm:"):
                    self._packages[name] = (graph.source, key[4:])
        self.resolutions: dict[tuple[str, int], Resolution] = {}
        self.reads: dict[tuple[str, str], list[FieldRead]] = defaultdict(list)
        self.callers: dict[tuple[str, str], list[Site]] = defaultdict(list)
        self.outgoing: dict[tuple[str, str], list[tuple[Reference, Resolution]]] = defaultdict(list)
        self.implementers: dict[tuple[str, str], list[tuple[str, Entity]]] = defaultdict(list)
        self.topics: dict[str, Topic] = {}
        self.requests: list[tuple[Site, str]] = []
        self.gaps = 0
        self._link()

    # --- names ----------------------------------------------------------------

    def entity(self, hit: Hit | None) -> Entity | None:
        if hit is None or hit.entity is None:
            return None
        return self.graphs[hit.source].entities.get(hit.entity)

    def _module(self, graph: SourceGraph, module: str) -> str | None:
        """Find a module inside a source, allowing index files and package roots."""
        for candidate in (module, f"{module}/index"):
            if candidate in graph.module_files:
                return candidate
        if "/" not in module and "." in module:
            matches = [name for name in graph.module_files if name.endswith("." + module)]
            return matches[0] if len(matches) == 1 else None
        return None

    def _foreign(self, source: str, module: str) -> tuple[SourceGraph, str, Quality] | None:
        """Find a module that another reviewed source publishes."""
        for package, (owner, folder) in self._packages.items():
            if module == package or module.startswith(package + "/"):
                graph = self.graphs[owner]
                inner = module[len(package) :].strip("/")
                paths = [inner, f"src/{inner}"] if inner else ["src/index", "index", "src/main"]
                for path in paths:
                    found = self._module(graph, "/".join(filter(None, [folder, path])))
                    if found is not None:
                        return graph, found, "declared"
                return None
        owners = self._module_sources.get(module, set()) - {source}
        if len(owners) == 1:
            return self.graphs[next(iter(owners))], module, "declared"
        if owners or "/" in module or not module:
            return None
        matches = [
            (graph, found)
            for graph in self.graphs.values()
            if graph.source != source and (found := self._module(graph, module)) is not None
        ]
        return (*matches[0], "inferred") if len(matches) == 1 else None

    def lookup(self, graph: SourceGraph, module: str, name: str, depth: int = 0) -> Hit | None:
        """An exported name of a module, following re-exports."""
        if depth > DEPTH:
            return None
        quality: Quality = "exact"
        inside = self._module(graph, module)
        if inside is None:
            foreign = self._foreign(graph.source, module)
            if foreign is None:
                return None
            graph, inside, quality = foreign
        first, _, rest = name.partition(".")
        found = graph.modules[inside].get(first) if inside in graph.modules else None
        if found:
            entity = found[0]
            if rest:
                inner = graph.members[entity.key].get(rest)
                if not inner:
                    return None
                entity = inner[0]
            return Hit(graph.source, entity.key, quality=quality)
        for file in graph.module_files.get(inside, []):
            if name in file.names:
                target, exported = file.names[name]
                if (target, exported) == (module, name):
                    continue
                if exported is None:
                    hit = self.module_hit(graph, target)
                else:
                    hit = self.lookup(graph, target, exported, depth + 1)
                return replace(hit, quality=weaker(hit.quality, quality)) if hit else None
            for target in file.reexports:
                if hit := self.lookup(graph, target, name, depth + 1):
                    return replace(hit, quality=weaker(hit.quality, quality))
        return None

    def module_hit(self, graph: SourceGraph, module: str) -> Hit | None:
        inside = self._module(graph, module)
        if inside is not None:
            return Hit(graph.source, module=inside)
        if foreign := self._foreign(graph.source, module):
            return Hit(foreign[0].source, module=foreign[1], quality=foreign[2])
        return None

    def name(self, graph: SourceGraph, file: FileGraph, origin: str, name: str) -> Hit | None:
        """Resolve a possibly dotted name the way the language's scoping would."""
        key = origin
        for _ in range(DEPTH):
            entity = graph.entities.get(key)
            if entity is None:
                break
            if entity.kind == "type":
                nested = [m for m in graph.members[key].get(name, []) if m.kind == "type"]
                if nested:
                    return Hit(graph.source, nested[0].key)
            key = entity.container
        if name in file.names:
            module, exported = file.names[name]
            if exported is None:
                return self.module_hit(graph, module)
            return self.lookup(graph, module, exported)
        head, _, rest = name.partition(".")
        if rest and head in file.names:
            module, exported = file.names[head]
            target = module if exported is None else f"{module}.{exported}"
            member = rest if exported is None else f"{exported}.{rest}"
            return self.lookup(graph, target, rest) or self.lookup(graph, module, member)
        for module in dict.fromkeys([file.module, *file.scopes, *graph.globals]):
            if hit := self.lookup(graph, module, name):
                return hit
        if rest:
            module, _, last = name.rpartition(".")
            return self.lookup(graph, module, last)
        return None

    # --- expressions ----------------------------------------------------------------

    def evaluate(
        self, graph: SourceGraph, file: FileGraph, origin: str, expr: Expr | None, depth: int = 0
    ) -> Hit | None:
        """The type (or module) of a value."""
        if expr is None or depth > DEPTH:
            return None
        cache = (graph.source, file.path, origin, expr)
        if cache in self._evaluated:
            return self._evaluated[cache]
        self._evaluated[cache] = None
        located = self.locate(graph, file, origin, expr, depth)
        found = self._value(located, depth)
        self._evaluated[cache] = found
        return found

    def _value(self, hit: Hit | None, depth: int) -> Hit | None:
        entity = self.entity(hit)
        if entity is None or hit is None or entity.kind in ("type", "function"):
            return hit
        return self._typed(hit, entity, depth)

    def _typed(self, hit: Hit, entity: Entity, depth: int) -> Hit | None:
        graph = self.graphs[hit.source]
        file = graph.files[entity.path]
        found = self.evaluate(graph, file, entity.key, entity.type, depth + 1)
        return replace(found, quality=weaker(found.quality, hit.quality)) if found else None

    def locate(
        self, graph: SourceGraph, file: FileGraph, origin: str, expr: Expr, depth: int = 0
    ) -> Hit | None:
        """The entity an expression names, for example a field rather than its type."""
        match expr:
            case ("self",):
                owner = graph.enclosing(origin, "type")
                return Hit(graph.source, owner.key) if owner else None
            case ("super",):
                owner = graph.enclosing(origin, "type")
                if owner and owner.bases:
                    return self.name(graph, file, owner.container or origin, owner.bases[0])
                return None
            case ("key", key):
                return Hit(graph.source, key)
            case ("type", name):
                return self.name(graph, file, origin, name)
            case ("message", identity):
                return Hit(graph.source, message=identity)
            case ("box", inner):
                hit = self.evaluate(graph, file, origin, inner, depth + 1)
                return Hit(hit.source, hit.entity, boxed=True) if hit else None
            case ("name", name):
                if file.language in IMPLICIT_THIS and (own := self._own(graph, origin, name)):
                    return own
                return self.name(graph, file, origin, name)
            case ("member", inner, name):
                hit = self.evaluate(graph, file, origin, inner, depth + 1)
                return self._member_hit(hit, name)
            case ("result", None, name):
                hit = self.locate(graph, file, origin, ("name", name), depth + 1)
                return self._returned(hit, depth)
            case ("result", inner, name):
                hit = self.evaluate(graph, file, origin, inner, depth + 1)
                return self._returned(self._member_hit(hit, name), depth)
            case ("parameter", inner):
                hit = self.locate(graph, file, origin, inner, depth + 1)
                function = self.entity(hit)
                if hit and function and function.kind == "function" and function.parameters:
                    owner = self.graphs[hit.source]
                    declared = function.parameters[0].type
                    if declared:
                        kind = (
                            ("box", ("type", declared[4:]))
                            if declared[:4] == "box:"
                            else ("type", declared)
                        )
                        return self.evaluate(
                            owner, owner.files[function.path], function.key, kind, depth + 1
                        )
        return None

    def _own(self, graph: SourceGraph, origin: str, name: str) -> Hit | None:
        """A bare name that means a member of an enclosing type."""
        owner = graph.enclosing(origin, "type")
        for _ in range(DEPTH):
            if owner is None:
                return None
            found, _ = self.find_member(graph, owner, name)
            if found:
                return Hit(found[0][0], found[0][1].key)
            owner = graph.enclosing(owner.container, "type") if owner.container else None
        return None

    def _member_hit(self, hit: Hit | None, name: str) -> Hit | None:
        if hit is None:
            return None
        if hit.boxed and plain(name) in c.BOX_MEMBERS:
            return Hit(hit.source, hit.entity, quality=hit.quality)
        graph = self.graphs[hit.source]
        if hit.module is not None:
            return self.lookup(graph, hit.module, name)
        entity = self.entity(hit)
        if entity is None or entity.kind != "type":
            return None
        found, _ = self.find_member(graph, entity, name)
        return Hit(found[0][0], found[0][1].key, quality=hit.quality) if found else None

    def _returned(self, hit: Hit | None, depth: int) -> Hit | None:
        entity = self.entity(hit)
        if entity is None or hit is None or entity.kind == "type":
            return hit
        return self._typed(hit, entity, depth)

    # --- members ----------------------------------------------------------------

    def bases(
        self, graph: SourceGraph, entity: Entity
    ) -> tuple[list[tuple[SourceGraph, Entity]], bool]:
        """All resolvable ancestors, and whether every one of them is known."""
        found: list[tuple[SourceGraph, Entity]] = []
        complete = True
        queue = [(graph, entity)]
        seen = {(graph.source, entity.key)}
        while queue and len(found) < 50:
            at, current = queue.pop(0)
            for name in current.bases:
                hit = self.name(at, at.files[current.path], current.container or current.key, name)
                base = self.entity(hit)
                if hit is None or base is None or base.kind != "type":
                    complete = False
                elif (hit.source, base.key) not in seen:
                    seen.add((hit.source, base.key))
                    found.append((self.graphs[hit.source], base))
                    queue.append(found[-1])
        return found, complete

    def find_member(
        self, graph: SourceGraph, entity: Entity, name: str
    ) -> tuple[list[tuple[str, Entity]], bool]:
        """Members called ``name``, and whether a negative answer can be trusted."""
        own = graph.members[entity.key].get(name) if entity.key in graph.members else None
        if own:
            return [(graph.source, item) for item in own if item.kind != "endpoint"], True
        ancestors, complete = self.bases(graph, entity)
        for at, base in ancestors:
            if name in at.members.get(base.key, {}):
                return [(at.source, item) for item in at.members[base.key][name]], True
        kinds = [entity, *(base for _, base in ancestors)]
        trusted = (
            complete
            and not any(item.open or "accessors" in item.traits for item in kinds)
            and entity.language != "javascript"
            and plain(name) not in IMPLICIT
            and not name.startswith("__")
            and not any(name in item.extensions for item in self.graphs.values())
        )
        return [], trusted

    def constructors(self, graph: SourceGraph, entity: Entity) -> list[Entity] | None:
        """Every way to construct a type, or None when that is not known."""
        found = list(graph.members[entity.key].get(".ctor", []))
        if entity.parameters is not None:
            found.append(entity)
        if found:
            return found
        ancestors, complete = self.bases(graph, entity)
        if entity.language == "python" and "record" in entity.traits and not ancestors and complete:
            fields = [
                m for ms in graph.members[entity.key].values() for m in ms if m.kind == "field"
            ]
            parameters = [Parameter(item.name, None, not item.optional) for item in fields]
            return [replace(entity, parameters=parameters)]
        return None

    # --- constants, routes and topics ---------------------------------------------------

    def constant(self, graph: SourceGraph, file: FileGraph, origin: str, text: Text | None) -> str:
        """Join a text, replacing what cannot be known with ``{}``."""
        parts = []
        for part in text or ():
            if isinstance(part, str):
                parts.append(part)
                continue
            entity = self.entity(self.locate(graph, file, origin, part))
            parts.append(entity.value if entity and entity.value is not None else "{}")
        return "".join(parts)

    def shape(self, hit: Hit | None) -> Shape | None:
        entity = self.entity(hit)
        if hit is None or entity is None or entity.kind != "type":
            return None
        graph = self.graphs[hit.source]
        ancestors, complete = self.bases(graph, entity)
        fields: dict[str, ShapeField] = {}
        for at, kind in [(graph, entity), *ancestors]:
            for members in at.members.get(kind.key, {}).values():
                for item in members:
                    if item.kind != "field" or "static" in item.traits:
                        continue
                    if not item.public and item.wire is None:
                        continue
                    name = item.wire or item.name
                    if name == "-":
                        continue
                    fields.setdefault(
                        plain(name),
                        ShapeField(
                            name, item.value_class, item.wire is not None, item.optional, item
                        ),
                    )
        if "validated" in entity.traits:
            complete = len(ancestors) == len(entity.bases) - 1
        return Shape(hit.source, entity, fields, complete and not entity.open)

    # --- linking ----------------------------------------------------------------

    def _link(self) -> None:
        for graph in self.graphs.values():
            for entity in graph.entities.values():
                if entity.kind == "type" and entity.bases:
                    for at, base in self.bases(graph, entity)[0]:
                        self.implementers[(at.source, base.key)].append((graph.source, entity))
        for graph in self.graphs.values():
            for index, reference in enumerate(graph.references):
                resolution = self._resolve(graph, reference)
                self.resolutions[(graph.source, index)] = resolution
                self.outgoing[(graph.source, reference.origin)].append((reference, resolution))
                site = Site(graph.source, reference)
                if reference.kind in ("call", "construct") and resolution.status == "resolved":
                    for target in resolution.targets:
                        self.callers[(resolution.source, target)].append(site)
                if reference.kind == "call" and resolution.status == "unknown":
                    self.gaps += 1

    def links(self, graph: SourceGraph) -> Iterator[tuple[Reference, Resolution]]:
        for index, reference in enumerate(graph.references):
            yield reference, self.resolutions[(graph.source, index)]

    def _resolve(self, graph: SourceGraph, reference: Reference) -> Resolution:
        file = graph.files[reference.path]
        site = Site(graph.source, reference)
        kind = reference.kind
        if kind in ("publish", "subscribe"):
            return self._topic(graph, file, site)
        if kind == "request":
            path = c.route(self.constant(graph, file, reference.origin, reference.text))
            if path:
                self.requests.append((site, path))
            return UNRESOLVED
        if kind == "config":
            return UNRESOLVED
        if kind in ("use", "construct"):
            hit = self.evaluate(graph, file, reference.origin, reference.receiver)
            entity = self.entity(hit)
            if hit is None or entity is None:
                return UNRESOLVED
            return Resolution("resolved", hit.source, (entity.key,), hit.quality)
        return self._member(graph, file, site)

    def _member(self, graph: SourceGraph, file: FileGraph, site: Site) -> Resolution:
        reference = site.reference
        if reference.receiver is None:
            found: list[tuple[str, Entity]] = []
            owner = graph.enclosing(reference.origin, "type")
            while owner and file.language in IMPLICIT_THIS and not found:
                found, _ = self.find_member(graph, owner, reference.name)
                owner = graph.enclosing(owner.container, "type") if owner.container else None
            if found:
                return Resolution("resolved", found[0][0], tuple(e.key for _, e in found))
            hit = self.name(graph, file, reference.origin, reference.name)
            if hit and hit.entity:
                siblings = self._overloads(hit)
                return Resolution("resolved", hit.source, siblings, hit.quality)
            return self._unexported(graph, file, reference.name)
        hit = self.evaluate(graph, file, reference.origin, reference.receiver)
        if hit is None:
            return UNRESOLVED
        if hit.message:
            self.reads[(graph.source, f"message:{hit.message}")].append(
                FieldRead(reference.name, site)
            )
            return UNRESOLVED
        if hit.module is not None:
            inner = self.lookup(self.graphs[hit.source], hit.module, reference.name)
            if inner and inner.entity:
                return Resolution("resolved", inner.source, self._overloads(inner), inner.quality)
            return UNRESOLVED
        entity = self.entity(hit)
        if entity is None or entity.kind != "type" or hit.boxed:
            return UNRESOLVED
        target = self.graphs[hit.source]
        members, trusted = self.find_member(target, entity, reference.name)
        name = reference.name
        if not members and reference.kind == "call" and reference.arguments == 0:
            # Generated accessors: getCustomerId() reads customerId.
            for prefix in ("get", "is"):
                if name.startswith(prefix) and len(name) > len(prefix):
                    bare = name[len(prefix)].lower() + name[len(prefix) + 1 :]
                    if inner := self.find_member(target, entity, bare)[0]:
                        members, name = inner, bare
        if not reference.write and (reference.kind == "read" or reference.arguments == 0):
            self.reads[(hit.source, entity.key)].append(FieldRead(name, site))
        if members:
            quality = hit.quality
            return Resolution("resolved", members[0][0], tuple(e.key for _, e in members), quality)
        if trusted:
            return Resolution("missing", hit.source, (), hit.quality, entity.key)
        return Resolution("unknown", hit.source, (), hit.quality, entity.key)

    def _overloads(self, hit: Hit) -> tuple[str, ...]:
        entity = self.entity(hit)
        assert entity
        graph = self.graphs[hit.source]
        group = (
            graph.members[entity.container]
            if entity.container
            else graph.modules[entity.key.split("::", 1)[0]]
        )
        same = [item.key for item in group.get(entity.name, []) if item.kind == entity.kind]
        return tuple(same) or (entity.key,)

    def _unexported(self, graph: SourceGraph, file: FileGraph, name: str) -> Resolution:
        """An explicitly imported name that its module, which we can read, lacks."""
        if name not in file.names or file.names[name][1] is None:
            return UNRESOLVED
        module, _ = file.names[name]
        inside, quality = self._module(graph, module), "exact"
        owner = graph
        if inside is None:
            foreign = self._foreign(graph.source, module)
            if foreign is None:
                return UNRESOLVED
            owner, inside, quality = foreign
        files = owner.module_files.get(inside, [])
        dynamic = any(item.reexports or item.broken for item in files)
        if not files or dynamic or files[0].language not in ("typescript", "python"):
            return UNRESOLVED
        return Resolution("missing", owner.source, (), quality, f"file:{files[0].path}")

    def _topic(self, graph: SourceGraph, file: FileGraph, site: Site) -> Resolution:
        reference = site.reference
        if reference.name:
            name = f"type:{plain(reference.name.rsplit('.', 1)[-1])}"
        else:
            name = self.constant(graph, file, reference.origin, reference.text)
            if not name.replace("{}", "").strip("./-_: "):
                file.gaps.append(("dynamic_topic", reference.line))
                return UNRESOLVED
        topic = self.topics.setdefault(name, Topic(name))
        sites = topic.publishers if reference.kind == "publish" else topic.subscribers
        sites.append(site)
        return UNRESOLVED

    def payload(self, site: Site) -> Shape | None:
        """The declared shape of a published or received message."""
        graph = self.graphs[site.source]
        file = graph.files[site.reference.path]
        return self.shape(self.evaluate(graph, file, site.reference.origin, site.reference.payload))

    def consumed(self, site: Site) -> tuple[Shape | None, list[FieldRead]]:
        """What a subscriber actually needs from the message."""
        graph = self.graphs[site.source]
        payload = site.reference.payload
        if payload and payload[0] == "message":
            return None, self.reads.get((graph.source, f"message:{payload[1]}"), [])
        shape = self.payload(site)
        if shape is None:
            return None, []
        found = []
        for item in self.reads.get((shape.source, shape.entity.key), []):
            if item.site is None or self.graphs[item.site.source].is_test(
                item.site.reference.origin
            ):
                continue
            members, _ = self.find_member(self.graphs[shape.source], shape.entity, item.name)
            entity = members[0][1] if members and members[0][1].kind == "field" else None
            if members and entity is None:
                continue
            wire = (entity.wire if entity else None) or item.name
            found.append(FieldRead(wire, item.site, entity))
        if "validated" in shape.entity.traits:
            found += [
                FieldRead(item.name, None, item.entity)
                for item in shape.fields.values()
                if not item.optional
            ]
        return shape, found

    def endpoints(self) -> Iterator[tuple[str, Entity]]:
        for graph in self.graphs.values():
            for entity in graph.entities.values():
                if entity.kind == "endpoint":
                    yield graph.source, entity

    def serving(self, method: str, path: str) -> list[tuple[str, Entity]]:
        return [
            (source, entity)
            for source, entity in self.endpoints()
            if entity.wire
            and c.same_route(entity.wire, path)
            and (entity.method == method or "ANY" in (entity.method, method))
        ]

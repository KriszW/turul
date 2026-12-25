"""The language-independent half of a source adapter.

A language module subclasses ``Walker`` and implements ``on_<node type>`` handlers
that call the helpers here. The helpers create entities and references and apply
the shared framework conventions, so that a message published from C# and one
published from Go produce the same kind of fact.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import ClassVar

from tree_sitter import Language, Node, Parser

from .. import conventions as c
from ..conventions import plain
from ..model import (
    UNKNOWN,
    Entity,
    EntityKind,
    Expr,
    FileGraph,
    Parameter,
    Reference,
    ReferenceKind,
    Text,
)


@dataclass(slots=True)
class Argument:
    node: Node
    name: str | None = None
    spread: bool = False


@dataclass(slots=True)
class Annotation:
    """An attribute, annotation or decorator."""

    name: str
    arguments: list[Argument] = field(default_factory=list)
    receiver: Expr | None = None
    node: Node | None = None


class Walker:
    language: ClassVar[str]
    extensions: ClassVar[tuple[str, ...]]
    grammar: ClassVar[Language]
    comments: ClassVar[frozenset[str]] = frozenset({"comment", "line_comment", "block_comment"})
    ignored_tokens: ClassVar[frozenset[str]] = frozenset()
    lambdas: ClassVar[frozenset[str]] = frozenset()
    strings: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, path: str, data: bytes, settings: dict[str, str]):
        self.path = path
        self.settings = settings
        self.root = Parser(self.grammar).parse(data).root_node
        self.file = FileGraph(path, self.language, self.module())
        self.file.broken = self.root.has_error
        self.owners: list[Entity] = []
        self.locals: list[dict[str, Expr]] = [{}]
        self.decoded: list[Expr] = []
        self.shapes = 0
        self.endpoints: dict[int, Entity] = {}
        self._keys: dict[str, int] = {}
        self._used: set[tuple[str, str]] = set()
        self._module = self.entity("module", path.rsplit("/", 1)[-1], self.root)
        self._module.key = f"file:{path}"

    # --- to implement ---------------------------------------------------------

    def module(self) -> str:
        """The module identity used to resolve names across files."""
        return self.path.rsplit(".", 1)[0]

    def expr(self, node: Node | None) -> Expr:
        raise NotImplementedError

    def text(self, node: Node | None) -> Text | None:
        """The value of a string expression, or None when it is not one."""
        raise NotImplementedError

    def shape(self, node: Node) -> dict[str, tuple[Node, str]] | None:
        """Fields of an object literal with a guess at each value class."""
        return None

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        """Names and declared types of a lambda's parameters."""
        return []

    # --- walking --------------------------------------------------------------

    def run(self) -> FileGraph:
        loose: list[str] = []
        for child in self.root.children:
            before = len(self.file.entities)
            self.visit(child)
            if len(self.file.entities) == before and not self.is_import(child):
                loose.extend(self.tokens(child))
        self._module.body = digest(loose)
        return self.file

    def is_import(self, node: Node) -> bool:
        return "import" in node.type or "using" in node.type or "package" in node.type

    def visit(self, node: Node | None) -> None:
        if node is None:
            return
        handler = getattr(self, f"on_{node.type}", None)
        if handler:
            handler(node)
        else:
            self.children(node)

    def children(self, node: Node, skip: Iterable[Node | None] = ()) -> None:
        skipped = {item.id for item in skip if item}
        for child in node.children:
            if child.is_named and child.id not in skipped:
                self.visit(child)

    def code(self, node: Node | None) -> str:
        return (node.text or b"").decode("utf-8", "replace") if node else ""

    def find(self, node: Node, *types: str) -> list[Node]:
        return [child for child in node.children if child.type in types]

    def first(self, node: Node, *types: str) -> Node | None:
        return next((child for child in node.children if child.type in types), None)

    def tokens(self, node: Node, skip: Node | None = None) -> Iterator[str]:
        """Leaf tokens without comments, layout and trailing commas."""
        pending = ""
        stack = [node]
        while stack:
            current = stack.pop()
            if current.type in self.comments or (skip and current.id == skip.id):
                continue
            if current.child_count:
                stack.extend(reversed(current.children))
                continue
            leaf = self.code(current)
            if leaf in self.ignored_tokens or not leaf.strip():
                continue
            if pending and leaf not in (")", "]", "}"):
                yield pending
            pending = "," if leaf == "," else ""
            if not pending:
                yield '"' if leaf == "'" else leaf

    # --- entities -------------------------------------------------------------

    @property
    def owner(self) -> Entity:
        return self.owners[-1] if self.owners else self._module

    @property
    def function(self) -> Entity | None:
        return next((item for item in reversed(self.owners) if item.kind == "function"), None)

    @property
    def enclosing_type(self) -> Entity | None:
        return next((item for item in reversed(self.owners) if item.kind == "type"), None)

    def entity(
        self,
        kind: EntityKind,
        name: str,
        node: Node,
        *,
        container: Entity | None = None,
        body: str = "",
        **values,
    ) -> Entity:
        parent = container or (self.owners[-1] if self.owners else None)
        qualified = f"{parent.key}.{name}" if parent else f"{self.file.module}::{name}"
        if kind != "type":
            count = self._keys[qualified] = self._keys.get(qualified, 0) + 1
            qualified = f"{qualified}#{count}" if count > 1 else qualified
        found = Entity(
            key=qualified,
            kind=kind,
            name=name,
            container=parent.key if parent else "",
            path=self.path,
            line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            language=self.language,
            body=body,
            **values,
        )
        self.file.entities.append(found)
        return found

    def declare_type(self, name: str, node: Node, body: Node | None, **values) -> Entity:
        header = digest(self.tokens(node, body))
        return self.entity("type", name, node, body=header, **values)

    def declare_function(
        self, name: str, node: Node, parameters: list[Parameter] | None, **values
    ) -> Entity:
        found = self.entity(
            "function", name, node, body=digest(self.tokens(node)), parameters=parameters, **values
        )
        for item in parameters or []:
            if item.type and plain(item.type.rsplit(".", 1)[-1]) in c.CANCELLATION:
                found.traits.add("cancellation")
        return found

    def declare_field(self, name: str, node: Node, type_name: str | None, **values) -> Entity:
        values.setdefault("value_class", value_class(type_name))
        found = self.entity(
            "field",
            name,
            node,
            body=digest(self.tokens(node)),
            type=type_expr(type_name),
            **values,
        )
        self.use(type_name, node)
        return found

    @contextmanager
    def inside(self, owner: Entity, names: dict[str, Expr] | None = None) -> Iterator[None]:
        self.owners.append(owner)
        self.locals.append(dict(names or {}))
        try:
            yield
        finally:
            self.owners.pop()
            self.locals.pop()

    @contextmanager
    def block(self, names: dict[str, Expr] | None = None) -> Iterator[None]:
        self.locals.append(dict(names or {}))
        try:
            yield
        finally:
            self.locals.pop()

    def bind(self, name: str, value: Expr) -> None:
        self.locals[-1][name] = value

    def named(self, name: str) -> Expr:
        for scope in reversed(self.locals):
            if name in scope:
                return scope[name]
        return ("name", name)

    def parameters_as_locals(self, parameters: list[Parameter]) -> dict[str, Expr]:
        return {item.name: type_expr(item.type) or UNKNOWN for item in parameters}

    # --- references -----------------------------------------------------------

    def refer(self, kind: ReferenceKind, name: str, node: Node, **values) -> Reference:
        found = Reference(
            kind=kind,
            origin=self.owner.key,
            name=name,
            path=self.path,
            line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            **values,
        )
        self.file.references.append(found)
        return found

    def use(self, type_name: str | None, node: Node) -> None:
        known = (self.owner.key, type_name or "")
        if type_name and value_class(type_name) == "unknown" and known not in self._used:
            self._used.add(known)
            self.refer("use", type_name, node, receiver=type_expr(type_name))

    def trait(self, name: str) -> None:
        if self.function:
            self.function.traits.add(name)

    def read(self, name: str, node: Node, receiver: Expr) -> None:
        if receiver != UNKNOWN:
            self.refer("read", name, node, receiver=receiver)

    def construct(self, type_name: str, node: Node, args: list[Argument] | None) -> None:
        if plain(type_name) in c.TRANSACTION:
            self.trait("transaction")
        self.refer(
            "construct",
            type_name,
            node,
            receiver=type_expr(type_name),
            **self._counted(args),
        )

    @staticmethod
    def _counted(args: list[Argument] | None) -> dict:
        if args is None or any(item.spread for item in args):
            return {"arguments": None}
        return {
            "arguments": sum(item.name is None for item in args),
            "named": tuple(sorted(item.name for item in args if item.name)),
        }

    def invoke(
        self,
        node: Node,
        receiver: Expr | None,
        receiver_name: str,
        name: str,
        args: list[Argument],
        *,
        awaited: bool = False,
        dropped: bool = False,
    ) -> None:
        """Record a call and whatever framework meaning it has."""
        short = plain(name)
        if receiver is None and any(name in scope for scope in self.locals):
            receiver = UNKNOWN
        texts = [self.text(item.node) for item in args]
        sql = any(t and isinstance(t[0], str) and c.SQL_WRITE.match(t[0]) for t in texts)
        self.refer(
            "call",
            name,
            node,
            receiver=receiver,
            awaited=awaited,
            dropped=dropped,
            write=bool(sql or c.WRITE.match(short)),
            **self._counted(args),
        )
        if short in c.TRANSACTION:
            self.trait("transaction")
        if short in c.LOCK and receiver_name:
            self.trait("lock")
        if short == "catch" and args:
            self.trait("error_handling")
        if short == "requireauthorization":
            # Either one endpoint, or a group or controller mapping for the whole host.
            target = self.endpoints.get(node.start_byte, self._module)
            target.traits.add("authorization")
        if short == "use" and any(self._authorizes(item.node) for item in args):
            self._module.traits.add("authorization")
        if short in c.CONFIG_CALLS and args:
            self.config(node, texts[0], default=len(args) > 1)
            return
        self._messages(node, short, args, texts)
        self._http(node, short, plain(receiver_name), args, texts)

    def _authorizes(self, node: Node) -> bool:
        return bool(c.AUTHORIZATION.match(plain(self.code(node).split("(", 1)[0])))

    def config(self, node: Node, key: Text | None, default: bool) -> None:
        if key and len(key) == 1 and isinstance(key[0], str) and c.CONFIG_KEY.match(key[0]):
            self.refer("config", key[0], node, default=default or self.has_fallback(node))
        else:
            self.file.gaps.append(("dynamic_config", node.start_point.row + 1))

    def has_fallback(self, node: Node) -> bool:
        """Whether an expression is the left side of ``??``, ``||`` or ``or``."""
        parent = node.parent
        while parent and parent.type in ("parenthesized_expression", "await_expression"):
            parent = parent.parent
        if parent is None or parent.type not in ("binary_expression", "boolean_operator"):
            return False
        operator = parent.child_by_field_name("operator")
        left = parent.child_by_field_name("left")
        inside = left is not None and left.start_byte <= node.start_byte < left.end_byte
        return inside and self.code(operator) in ("??", "||", "or")

    # --- messages -------------------------------------------------------------

    def _messages(
        self, node: Node, short: str, args: list[Argument], texts: list[Text | None]
    ) -> None:
        if short not in c.PUBLISH and short not in c.SUBSCRIBE:
            return
        options = self.shape(args[0].node) if len(args) == 1 and args else None
        if options:
            topic_at = next((options[n][0] for n in c.TOPIC_ARGUMENTS if n in options), None)
            if topic_at is None:
                return
            topic, rest = self.text(topic_at) or self._symbol(topic_at), []
            payload = self._nested_payload(args[0].node)
        else:
            position = next((i for i, a in enumerate(args) if a.name in c.TOPIC_ARGUMENTS), 0)
            topic = None
            if args:
                topic = texts[position] or self._symbol(args[position].node)
            rest = [item for index, item in enumerate(args) if index != position]
            payload = None
        if short in c.PUBLISH:
            if args and not options and not rest:
                shape = self._payload(args[0].node)
                if shape and shape[0] == "type":
                    self.refer("publish", shape[1], node, payload=shape)
                return
            if not options and not rest:
                return
            if not self._topic_like(topic):
                return
            payload = payload or self._choose_payload(rest)
            self.refer("publish", "", node, text=topic, payload=payload)
        else:
            if not self._topic_like(topic):
                return
            self.subscribe(node, topic, rest[0].node if rest else None)

    def _symbol(self, node: Node) -> Text | None:
        found = self.expr(node)
        return (found,) if found[0] in ("name", "member") else None

    @staticmethod
    def _topic_like(topic: Text | None) -> bool:
        if not topic:
            return False
        if len(topic) == 1 and isinstance(topic[0], str):
            return bool(c.TOPIC.match(topic[0]))
        return True

    def _choose_payload(self, args: list[Argument]) -> Expr | None:
        for item in args:
            if item.name in c.PAYLOAD_ARGUMENTS:
                return self._payload(item.node)
        for item in args:
            found = self._payload(item.node)
            if found and not (
                found[0] == "type"
                and (plain(found[1]) in c.CANCELLATION or value_class(found[1]) != "unknown")
            ):
                return found
        return None

    def _payload(self, node: Node) -> Expr | None:
        if fields := self.shape(node):
            return self.declare_shape(node, fields)
        found = self.expr(node)
        return None if found == UNKNOWN else found

    def _nested_payload(self, node: Node) -> Expr | None:
        stack = [node]
        while stack:
            current = stack.pop(0)
            fields = self.shape(current) or {}
            for name in c.PAYLOAD_ARGUMENTS:
                if name in fields:
                    return self._payload(fields[name][0])
            stack.extend(child for child in current.children if child.is_named)
        return None

    def declare_shape(self, node: Node, fields: dict[str, tuple[Node, str]]) -> Expr:
        """An anonymous object literal becomes a type with known fields."""
        self.shapes += 1
        name = f"~shape{self.shapes}"
        shape = self.entity("type", name, node, traits={"shape"}, open="..." in fields)
        for key, (at, guess) in fields.items():
            if key != "...":
                item = self.entity("field", key, at, container=shape, value_class=guess)
                item.wire = key
        return ("key", shape.key)

    def subscribe(self, node: Node, topic: Text, handler: Node | None) -> None:
        payload: Expr | None = None
        reference = self.refer("subscribe", "", node, text=topic)
        if handler is not None and handler.type in self.lambdas:
            parameters = self.handler_parameters(handler)
            known = [t for _, t in parameters if t and value_class(t) == "unknown"]
            if known:
                payload = type_expr(known[0])
            elif parameters and parameters[0][1] is None:
                # Untyped: remember reads through the parameter itself.
                payload = ("message", f"{self.path}:{node.start_byte}")
                self.pending_message = (handler.id, payload)
            else:
                payload = ("decoded", handler.id)
        elif handler is not None:
            target = self.expr(handler)
            payload = ("parameter", target) if target != UNKNOWN else None
        reference.payload = payload

    pending_message: tuple[int, Expr] | None = None

    def lambda_locals(self, node: Node) -> dict[str, Expr]:
        found = {}
        message = self.pending_message
        for index, (name, declared) in enumerate(self.handler_parameters(node)):
            value = type_expr(declared) or UNKNOWN
            if index == 0 and message and message[0] == node.id:
                value = message[1]
            found[name] = value
        return found

    @contextmanager
    def handler(self, node: Node) -> Iterator[None]:
        """Walk a lambda, then settle a subscription that waited for a decoded type."""
        before, self.decoded = self.decoded, []
        with self.block(self.lambda_locals(node)):
            yield
        for item in self.file.references:
            if item.payload == ("decoded", node.id):
                item.payload = self.decoded[0] if self.decoded else None
        self.decoded = before

    # --- HTTP -----------------------------------------------------------------

    def endpoint(
        self,
        node: Node,
        method: str,
        path: Text | None,
        *,
        prefix: Text = (),
        handler: Expr | None = None,
        traits: Iterable[str] = (),
        container: Entity | None = None,
    ) -> Entity | None:
        if path is None:
            self.file.gaps.append(("dynamic_route", node.start_point.row + 1))
            return None
        joined = "/".join(
            self.flat(part).strip("/") for part in (prefix, path) if self.flat(part).strip("/")
        )
        normalized = c.route("/" + joined)
        assert normalized
        parent = container or self.owner
        found = self.entity(
            "endpoint",
            f"{method} {normalized}",
            node,
            container=parent,
            method=method,
            wire=normalized,
            handler=handler,
            traits=set(traits),
            body=digest([method, normalized]),
        )
        self.endpoints[node.start_byte] = found
        return found

    @staticmethod
    def flat(text: Text) -> str:
        return "".join(part if isinstance(part, str) else "{}" for part in text)

    def _http(
        self,
        node: Node,
        short: str,
        receiver: str,
        args: list[Argument],
        texts: list[Text | None],
    ) -> None:
        if not args:
            return
        url = texts[0]
        # ASP.NET minimal APIs
        if short.startswith("map") and short[3:] in c.VERBS and len(args) > 1:
            self._register(node, short[3:].upper(), url, args[1:])
            return
        if short in ("handlefunc", "handle") and len(args) > 1 and url:
            method, _, path = self.flat(url).partition(" ")
            if not path:
                method, path = "ANY", method
            self._register(node, method, (path,), args[1:])
            return
        if short in c.VERBS and len(args) > 1 and c.ROUTERS.search(receiver):
            last = args[-1].node
            is_handler = last.type in self.lambdas or self.expr(last)[0] in ("name", "member")
            if is_handler and url and self.flat(url).startswith("/"):
                self._register(node, short.upper(), url, args[1:])
                return
        if short == "fetch" and not receiver:
            options = self.shape(args[1].node) if len(args) > 1 else {}
            method = "GET"
            if len(args) > 1:
                at = (options or {}).get("method")
                literal = self.text(at[0]) if at else None
                method = self.flat(literal).upper() if literal else ("GET" if options else "ANY")
            self.request(node, method, url)
        elif short in c.REQUESTS:
            self.request(node, c.REQUESTS[short], url)
        elif short in c.VERBS and c.CLIENTS.search(receiver):
            if url and ("/" in self.flat(url)):
                self.request(node, short.upper(), url)
        elif short in ("newrequest", "newrequestwithcontext"):
            offset = short.endswith("context")
            if len(args) > offset + 1:
                verb = texts[offset] or self._verb_constant(args[offset].node)
                self.request(node, self.flat(verb).upper() or "ANY", texts[offset + 1])

    def _verb_constant(self, node: Node) -> Text:
        name = plain(self.code(node))
        return next(((verb,) for verb in c.VERBS if name.endswith(f"method{verb}")), ())

    def request(self, node: Node, method: str, url: Text | None) -> None:
        if not url or c.route(self.flat(url)) is None:
            self.file.gaps.append(("dynamic_route", node.start_point.row + 1))
            return
        self.refer("request", "", node, text=url, method=method)

    def _register(
        self, node: Node, method: str, path: Text | None, handlers: list[Argument]
    ) -> None:
        traits = set()
        for item in handlers[:-1]:
            if self._authorizes(item.node):
                traits.add("authorization")
        last = handlers[-1].node
        if ("call" in last.type or "invocation" in last.type) and self._authorizes(last):
            traits.add("authorization")
        target = None if last.type in self.lambdas else self.expr(last)
        self.endpoint(node, method, path, handler=target, traits=traits)

    # --- annotations ------------------------------------------------------------

    def annotated(self, owner: Entity, annotations: list[Annotation]) -> None:
        """Apply attributes, annotations or decorators to a declaration."""
        for item in annotations:
            short = plain(item.name)
            if c.AUTHORIZATION.match(short):
                owner.traits.add("authorization")
            if short in c.ANONYMOUS:
                owner.traits.add("anonymous")
            if short in c.TRANSACTION:
                owner.traits.add("transaction")
            if short in c.TEST:
                owner.traits.add("test")

    def annotation_text(self, item: Annotation, *names: str) -> Text | None:
        for argument in item.arguments:
            if argument.name is None or argument.name in names:
                return self.text(argument.node) or self._symbol(argument.node)
        return None

    def framework(
        self, function: Entity, annotations: list[Annotation], prefix: Text, first: str | None
    ) -> None:
        """Endpoints and subscriptions declared by annotating ``function``."""
        for item in annotations:
            short, node = plain(item.name), item.node
            if node is None:
                continue
            verb = c.ROUTE_ANNOTATIONS.get(short)
            routed = short in c.VERBS and item.receiver is not None
            if verb or routed:
                path = self.annotation_text(item, "value", "path") if item.arguments else ()
                self.endpoint(node, verb or short.upper(), path, prefix=prefix, container=function)
            elif short == "route" and item.receiver is not None:
                for method in self._methods(item):
                    path = self.annotation_text(item, "rule", "path")
                    self.endpoint(node, method, path, prefix=prefix, container=function)
            elif short in c.SUBSCRIBE_ANNOTATIONS or (
                short in c.SUBSCRIBE and item.receiver is not None
            ):
                topic = self.annotation_text(item, *c.TOPIC_ARGUMENTS)
                if self._topic_like(topic):
                    reference = self.refer("subscribe", "", node, text=topic)
                    reference.origin = function.key
                    reference.payload = type_expr(first)
                else:
                    self.file.gaps.append(("dynamic_topic", node.start_point.row + 1))

    def _methods(self, item: Annotation) -> list[str]:
        for argument in item.arguments:
            if argument.name == "methods":
                texts = [self.text(child) for child in argument.node.named_children]
                return [self.flat(text).upper() for text in texts if text] or ["GET"]
        return ["GET"]


def digest(tokens: Iterable[str]) -> str:
    return hashlib.sha256("\0".join(tokens).encode()).hexdigest()[:24]


def value_class(type_name: str | None) -> str:
    if not type_name:
        return "unknown"
    if type_name.endswith("[]"):
        return "list"
    return c.VALUE_CLASSES.get(plain(type_name.rsplit(".", 1)[-1]), "unknown")


def type_expr(type_name: str | None) -> Expr | None:
    if not type_name:
        return None
    if type_name.startswith("box:"):
        return ("box", ("type", type_name[4:]))
    return ("type", type_name)

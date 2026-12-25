"""Python syntax."""

from __future__ import annotations

import tree_sitter_python
from tree_sitter import Language, Node

from .. import conventions as c
from ..conventions import plain
from ..model import UNKNOWN, Expr, Parameter, Text
from .base import Annotation, Argument, Walker, type_expr, value_class
from .csharp import unwrap

GUESS = {
    "string": "string",
    "integer": "number",
    "float": "number",
    "true": "boolean",
    "false": "boolean",
    "list": "list",
    "dictionary": "map",
}


class Python(Walker):
    language = "python"
    extensions = (".py",)
    grammar = Language(tree_sitter_python.language())
    lambdas = frozenset({"lambda"})

    def module(self) -> str:
        name = self.path.removesuffix(".py").removesuffix("/__init__")
        return name.replace("/", ".")

    # --- files ----------------------------------------------------------------

    def on_import_statement(self, node: Node) -> None:
        for item in node.named_children:
            if item.type == "aliased_import":
                name = self.code(item.child_by_field_name("name"))
                self.file.names[self.code(item.child_by_field_name("alias"))] = (name, None)
            elif item.type == "dotted_name":
                name = self.code(item)
                self.file.names[name.split(".", 1)[0]] = (name.split(".", 1)[0], None)

    def on_import_from_statement(self, node: Node) -> None:
        source = node.child_by_field_name("module_name")
        module = self.code(source)
        if source is not None and source.type == "relative_import":
            dots = len(module) - len(module.lstrip("."))
            package = self.path.split("/")[:-1]
            package = package[: len(package) - (dots - 1)] if dots > 1 else package
            module = ".".join([*package, *filter(None, [module.lstrip(".")])])
        if self.first(node, "wildcard_import"):
            self.file.scopes.append(module)
            self.file.reexports.append(module)
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                name = self.code(item.child_by_field_name("name"))
                self.file.names[self.code(item.child_by_field_name("alias"))] = (module, name)
            else:
                self.file.names[self.code(item)] = (module, self.code(item))

    # --- declarations ------------------------------------------------------------

    def on_decorated_definition(self, node: Node) -> None:
        self._decorators = [self._annotation(item) for item in self.find(node, "decorator")]
        for item in self.find(node, "decorator"):
            for argument in self._annotation(item).arguments:
                self.visit(argument.node)
        definition = node.child_by_field_name("definition")
        self._outer = node
        self.visit(definition)

    _decorators: list[Annotation] = []
    _outer: Node | None = None

    def _annotation(self, node: Node) -> Annotation:
        target = node.named_children[0]
        args: list[Argument] = []
        if target.type == "call":
            args = self.arguments(target.child_by_field_name("arguments"))
            target = target.child_by_field_name("function") or target
        if target.type == "attribute":
            receiver = self.expr(target.child_by_field_name("object"))
            return Annotation(
                self.code(target.child_by_field_name("attribute")), args, receiver, node
            )
        return Annotation(self.code(target), args, None, node)

    def _take(self, node: Node) -> tuple[list[Annotation], Node]:
        found, outer = self._decorators, self._outer or node
        self._decorators, self._outer = [], None
        return found, outer

    def on_class_definition(self, node: Node) -> None:
        annotations, outer = self._take(node)
        listed = node.child_by_field_name("superclasses")
        bases = []
        for item in listed.named_children if listed else []:
            if item.type == "subscript":
                item = item.child_by_field_name("value") or item
            if item.type in ("identifier", "attribute"):
                bases.append(self.code(item))
        body = node.child_by_field_name("body")
        found = self.declare_type(
            self.code(node.child_by_field_name("name")), outer, body, bases=bases
        )
        self.annotated(found, annotations)
        plain_bases = {plain(base.rsplit(".", 1)[-1]) for base in bases}
        found.public = not found.name.startswith("_")
        if "basemodel" in plain_bases:
            found.traits |= {"validated", "record"}
        if any(
            "dataclass" in plain(item.name) or plain(item.name) == "define" for item in annotations
        ):
            found.traits.add("record")
        generated = [item for item in annotations if "record" not in found.traits]
        if generated or "metaclass" in self.code(listed) or "__getattr__" in self.code(body):
            found.open = True
        with self.inside(found):
            if body:
                self.children(body)

    def parameters(self, node: Node | None) -> list[Parameter]:
        found: list[Parameter] = []
        keyword_only = False
        for item in node.named_children if node else []:
            kind = item.type
            if kind == "positional_separator" or kind == "comment":
                continue
            if kind == "keyword_separator":
                keyword_only = True
                continue
            splat = (
                item
                if "splat" in kind
                else self.first(item, "list_splat_pattern", "dictionary_splat_pattern")
            )
            if splat is not None:
                found.append(Parameter(self.code(splat).lstrip("*"), None, False, True))
                keyword_only = True
                continue
            name = item.child_by_field_name("name") or (
                item if kind == "identifier" else item.named_children[0]
            )
            found.append(
                Parameter(
                    self.code(name),
                    self.type_name(item.child_by_field_name("type")),
                    item.child_by_field_name("value") is None,
                    keyword_only=keyword_only,
                )
            )
        return found

    def on_function_definition(self, node: Node) -> None:
        annotations, outer = self._take(node)
        listed = node.child_by_field_name("parameters")
        parameters = self.parameters(listed)
        static = any(plain(item.name) == "staticmethod" for item in annotations)
        method = bool(self.owners and self.owners[-1].kind == "type")
        name = self.code(node.child_by_field_name("name"))
        returns = self.type_name(node.child_by_field_name("return_type"))
        if method and not static:
            parameters = parameters[1:]
        found = self.declare_function(
            ".ctor" if name == "__init__" else name,
            outer,
            parameters,
            type=type_expr(returns),
            public=not name.startswith("_") or name.startswith("__"),
        )
        if any(child.type == "async" for child in node.children):
            found.traits.add("async")
        if name.startswith("test_"):
            found.traits.add("test")
        if any(plain(item.name) in ("property", "cachedproperty") for item in annotations):
            found.traits.add("property")
        self.annotated(found, annotations)
        if c.AUTHORIZATION.search(plain(self.code(listed))) or self._depends(listed):
            found.traits.add("authorization")
        for item in parameters:
            self.use(item.type, node)
        self.use(returns, node)
        useful = [p.type for p in parameters if p.type and value_class(p.type) == "unknown"]
        self.framework(found, annotations, (), useful[0] if useful else None)
        names = self.parameters_as_locals(parameters)
        if method and not static:
            names["self"] = names["cls"] = ("self",)
        with self.inside(found, names):
            for item in listed.named_children if listed else []:
                self.visit(item.child_by_field_name("value"))
            self.visit(node.child_by_field_name("body"))

    def _depends(self, listed: Node | None) -> bool:
        """FastAPI dependencies that establish who is calling."""
        stack = [listed] if listed else []
        while stack:
            item = stack.pop()
            if item.type == "call":
                name = plain(self.code(item.child_by_field_name("function")))
                if name.endswith("security"):
                    return True
                if name.endswith("depends"):
                    argument = plain(self.code(item.child_by_field_name("arguments")))
                    return any(hint in argument for hint in ("auth", "user", "permission", "role"))
            stack += item.named_children
        return False

    def on_assignment(self, node: Node) -> None:
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        declared = self.type_name(node.child_by_field_name("type"))
        self.visit(right)
        if left is None:
            return
        name = self.code(left)
        owner = self.owners[-1] if self.owners else None
        value = type_expr(declared) or self.expr(right)
        if left.type == "attribute":
            target = left.child_by_field_name("object")
            kind = self.enclosing_type
            if self.code(target) == "self" and kind:
                field_name = self.code(left.child_by_field_name("attribute"))
                if not any(
                    e.container == kind.key and e.name == field_name for e in self.file.entities
                ):
                    found = self.entity(
                        "field",
                        field_name,
                        node,
                        container=kind,
                        type=value,
                        public=False,
                        body=field_name,
                    )
                    found.value_class = value_class(declared)
            else:
                self.visit(left)
        elif left.type == "identifier" and owner is not None and owner.kind == "type":
            wire = self._alias(right) or name
            self.declare_field(
                name,
                node,
                declared,
                wire=wire,
                optional=right is not None and not self._required_field(right),
                value=self._constant(right),
            )
        elif left.type == "identifier" and owner is None:
            self.entity("variable", name, node, type=value, value=self._constant(right), body=name)
        elif left.type == "identifier":
            self.bind(name, value)
        else:
            self.visit(left)

    def _alias(self, node: Node | None) -> str | None:
        if node is None or node.type != "call":
            return None
        for item in self.arguments(node.child_by_field_name("arguments")):
            if item.name in ("alias", "validation_alias", "serialization_alias"):
                return self._constant(item.node)
        return None

    def _required_field(self, node: Node) -> bool:
        if node.type != "call" or not self.code(node).startswith(("Field(", "field(")):
            return False
        args = self.arguments(node.child_by_field_name("arguments"))
        return not any(a.name in (None, "default", "default_factory") for a in args)

    def _constant(self, node: Node | None) -> str | None:
        text = self.text(node)
        return text[0] if text and len(text) == 1 and isinstance(text[0], str) else None

    # --- statements ---------------------------------------------------------------

    def on_with_statement(self, node: Node) -> None:
        for clause in self.find(node, "with_clause"):
            for item in self.find(clause, "with_item"):
                value = item.child_by_field_name("value")
                alias = None
                if value is not None and value.type == "as_pattern":
                    alias = value.child_by_field_name("alias")
                    value = value.named_children[0]
                last = plain(self.code(value).split("(", 1)[0].rsplit(".", 1)[-1])
                if last.endswith(("lock", "mutex", "semaphore")):
                    self.trait("lock")
                self.visit(value)
                if alias is not None:
                    self.bind(self.code(alias), self.expr(value))
        self.visit(node.child_by_field_name("body"))

    def on_try_statement(self, node: Node) -> None:
        if self.first(node, "except_clause", "except_group_clause"):
            self.trait("error_handling")
        self.children(node)

    # --- expressions ----------------------------------------------------------------

    def arguments(self, node: Node | None) -> list[Argument]:
        found = []
        for item in node.named_children if node else []:
            if item.type == "comment":
                continue
            if item.type == "keyword_argument":
                value = item.child_by_field_name("value")
                if value:
                    found.append(Argument(value, self.code(item.child_by_field_name("name"))))
            else:
                found.append(Argument(item, None, "splat" in item.type))
        return found

    def _callee(self, node: Node) -> tuple[Expr | None, str, str, Node | None]:
        target = node.child_by_field_name("function")
        if target is not None and target.type == "attribute":
            owner = target.child_by_field_name("object")
            tail = self.code(owner).split("(", 1)[0].rsplit(".", 1)[-1]
            return self.expr(owner), tail, self.code(target.child_by_field_name("attribute")), owner
        return None, "", self.code(target) if target and target.type == "identifier" else "", target

    def on_call(self, node: Node) -> None:
        receiver, owner_name, name, owner = self._callee(node)
        listed = node.child_by_field_name("arguments")
        args = self.arguments(listed)
        short = plain(name)
        if self.code(owner) == "os.environ" and name in ("get", "setdefault") and args:
            self.config(node, self.text(args[0].node), default=len(args) > 1)
        elif name:
            for item in args:
                if item.name == "dependencies" and "auth" in plain(self.code(item.node)):
                    self._module.traits.add("authorization")
            if short in ("modelvalidate", "modelvalidatejson", "parseobj", "parseraw") and receiver:
                self.decoded.append(receiver)
            parent = node.parent or node
            self.invoke(
                node,
                receiver,
                owner_name,
                name,
                args,
                awaited=parent.type == "await",
                dropped=parent.type == "expression_statement",
            )
        if owner is not None and owner.type != "identifier":
            self.visit(owner)
        self.visit(listed)

    def on_keyword_argument(self, node: Node) -> None:
        self.visit(node.child_by_field_name("value"))

    def on_attribute(self, node: Node) -> None:
        owner = node.child_by_field_name("object")
        self.read(self.code(node.child_by_field_name("attribute")), node, self.expr(owner))
        self.visit(owner)

    def on_subscript(self, node: Node) -> None:
        if self.code(node.child_by_field_name("value")) in ("os.environ", "environ"):
            self.config(node, self.text(node.child_by_field_name("subscript")), default=False)
            return
        owner = self.expr(node.child_by_field_name("value"))
        key = self._constant(node.child_by_field_name("subscript"))
        if key and owner[0] == "message":
            self.read(key, node, owner)
        self.children(node)

    def expr(self, node: Node | None) -> Expr:
        if node is None:
            return UNKNOWN
        if node.type == "identifier":
            return self.named(self.code(node))
        if node.type == "attribute":
            owner = self.expr(node.child_by_field_name("object"))
            name = self.code(node.child_by_field_name("attribute"))
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if node.type in ("await", "parenthesized_expression"):
            return self.expr(node.named_children[0]) if node.named_children else UNKNOWN
        if node.type == "call":
            receiver, _, name, _ = self._callee(node)
            short = plain(name)
            args = self.arguments(node.child_by_field_name("arguments"))
            if short in c.SERIALIZE and args:
                return self.expr(args[0].node)
            if short in c.SERIALIZE_SELF and receiver:
                return receiver
            if short in ("modelvalidate", "modelvalidatejson", "parseobj") and receiver:
                return receiver
            if not name or receiver == UNKNOWN:
                return UNKNOWN
            return ("result", receiver, name)
        return UNKNOWN

    def text(self, node: Node | None) -> Text | None:
        if node is None:
            return None
        if node.type == "string":
            parts: list = []
            for child in node.named_children:
                if child.type == "interpolation":
                    parts.append(self.expr(child.child_by_field_name("expression")))
                elif child.type in ("string_content", "escape_sequence"):
                    parts.append(self.code(child))
            return tuple(parts) or ("",)
        if node.type == "parenthesized_expression" and node.named_children:
            return self.text(node.named_children[0])
        if node.type == "binary_operator":
            if self.code(node.child_by_field_name("operator")) != "+":
                return None
            sides = [node.child_by_field_name(side) for side in ("left", "right")]
            texts = [self.text(side) for side in sides]
            if not any(texts):
                return None
            return tuple(
                part
                for side, text in zip(sides, texts, strict=True)
                for part in (text or (self.expr(side),))
            )
        return None

    def shape(self, node: Node) -> dict[str, tuple[Node, str]] | None:
        if node.type == "call":
            args = self.arguments(node.child_by_field_name("arguments"))
            receiver, _, name, owner = self._callee(node)
            if plain(name) in c.SERIALIZE and args:
                return self.shape(args[0].node)
            if plain(name) in c.SERIALIZE_SELF and owner is not None and receiver:
                return self.shape(owner)
        if node.type != "dictionary":
            return None
        found: dict[str, tuple[Node, str]] = {}
        for item in node.named_children:
            key = self._constant(item.child_by_field_name("key")) if item.type == "pair" else None
            value = item.child_by_field_name("value")
            if key is None or value is None:
                found["..."] = (item, "unknown")
            else:
                found[key] = (value, GUESS.get(value.type, "unknown"))
        return found or None

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        return [
            (item.name, item.type)
            for item in self.parameters(node.child_by_field_name("parameters"))
        ]

    def on_lambda(self, node: Node) -> None:
        with self.handler(node):
            self.visit(node.child_by_field_name("body"))

    def type_name(self, node: Node | None) -> str | None:
        if node is None:
            return None
        if node.type == "type":
            return self.type_name(node.named_children[0]) if node.named_children else None
        if node.type == "string":
            text = self._constant(node)
            return text if text and text.replace(".", "").isidentifier() else None
        if node.type in ("generic_type", "subscript"):
            name = self.code(node.named_children[0])
            rest = [self.type_name(n) for n in node.named_children[1:]]
            listed = self.first(node, "type_parameter")
            if listed:
                rest = [self.type_name(n) for n in listed.named_children]
            return unwrap(name, rest)
        if node.type in ("binary_operator", "union_type"):
            options = [n for n in node.named_children if self.code(n) != "None"]
            return self.type_name(options[0]) if len(options) == 1 else None
        if node.type in ("identifier", "attribute"):
            name = self.code(node)
            return None if name in ("Any", "object") else name
        return None

"""TypeScript, TSX and JavaScript syntax."""

from __future__ import annotations

import posixpath

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node

from .. import conventions as c
from ..conventions import plain
from ..model import UNKNOWN, Expr, Parameter, Text
from .base import Annotation, Argument, Walker, type_expr, value_class
from .csharp import unwrap

GUESS = {
    "string": "string",
    "template_string": "string",
    "number": "number",
    "true": "boolean",
    "false": "boolean",
    "array": "list",
}


class TypeScript(Walker):
    language = "typescript"
    extensions = (".ts", ".mts", ".cts")
    grammar = Language(tree_sitter_typescript.language_typescript())
    ignored_tokens = frozenset({";"})
    lambdas = frozenset({"arrow_function", "function_expression"})

    def module(self) -> str:
        name = self.path.rsplit(".", 1)[0]
        return name.removesuffix(".d")

    def specifier(self, node: Node | None) -> str | None:
        """A module identity: a repository path, or a package name as written."""
        text = self.text(node)
        if not text or not isinstance(text[0], str) or len(text) != 1:
            return None
        name = text[0]
        if name.startswith("."):
            name = posixpath.normpath(posixpath.join(posixpath.dirname(self.path), name))
            for suffix in (".js", ".ts", ".tsx", ".jsx", ".mjs"):
                name = name.removesuffix(suffix)
        return name

    # --- files ----------------------------------------------------------------

    def on_import_statement(self, node: Node) -> None:
        module = self.specifier(node.child_by_field_name("source"))
        clause = self.first(node, "import_clause")
        if module is None or clause is None:
            return
        for item in clause.named_children:
            if item.type == "identifier":
                self.file.names[self.code(item)] = (module, "default")
            elif item.type == "namespace_import":
                self.file.names[self.code(item.named_children[0])] = (module, None)
            elif item.type == "named_imports":
                self._specifiers(item, "import_specifier", module)

    def _specifiers(self, node: Node, kind: str, module: str) -> None:
        for item in self.find(node, kind):
            name = self.code(item.child_by_field_name("name"))
            alias = self.code(item.child_by_field_name("alias")) or name
            self.file.names[alias] = (module, name)

    def on_export_statement(self, node: Node) -> None:
        source = node.child_by_field_name("source")
        module = self.specifier(source) if source else None
        clause = self.first(node, "export_clause")
        if module and clause:
            self._specifiers(clause, "export_specifier", module)
        elif module:
            self.file.reexports.append(module)
        declaration = node.child_by_field_name("declaration")
        self._decorators = [self._annotation(item) for item in self.find(node, "decorator")]
        value = node.child_by_field_name("value")
        self.visit(declaration or value)
        self._decorators = []
        named = declaration.child_by_field_name("name") if declaration else value
        if any(child.type == "default" for child in node.children) and named is not None:
            self.file.names["default"] = (self.file.module, self.code(named))

    # --- declarations ------------------------------------------------------------

    def _annotation(self, node: Node) -> Annotation:
        target = node.named_children[0]
        if target.type != "call_expression":
            return Annotation(self.code(target), [], None, node)
        function = target.child_by_field_name("function")
        receiver = None
        name = self.code(function)
        if function is not None and function.type == "member_expression":
            receiver = self.expr(function.child_by_field_name("object"))
            name = self.code(function.child_by_field_name("property"))
        args = self.arguments(target.child_by_field_name("arguments"))
        return Annotation(name, args, receiver, node)

    _decorators: list[Annotation] = []
    _prefix: Text | None = None

    def parameters(self, node: Node | None) -> list[Parameter]:
        found = []
        for item in node.named_children if node else []:
            if item.type in ("comment", "decorator"):
                continue
            pattern = item.child_by_field_name("pattern") or item
            if self.code(pattern) == "this":
                continue
            variadic = pattern.type == "rest_pattern"
            optional = (
                item.type in ("optional_parameter", "assignment_pattern")
                or item.child_by_field_name("value") is not None
            )
            if item.type == "assignment_pattern":
                pattern = item.child_by_field_name("left") or pattern
            simple = pattern.type == "identifier"
            found.append(
                Parameter(
                    self.code(pattern) if simple else "~pattern",
                    self.type_name(item.child_by_field_name("type")),
                    not optional and not variadic,
                    variadic,
                )
            )
        return found

    def _heritage(self, node: Node) -> list[str]:
        names = []
        stack = self.find(node, "class_heritage", "extends_type_clause", "extends_clause")
        while stack:
            item = stack.pop()
            if item.type in ("type_identifier", "identifier", "member_expression"):
                names.append(self.code(item))
            elif item.type != "type_arguments":
                stack += item.named_children
        return names

    def on_class_declaration(self, node: Node) -> None:
        name = self.code(node.child_by_field_name("name")) or "~class"
        body = node.child_by_field_name("body")
        annotations = self._decorators + [
            self._annotation(item) for item in self.find(node, "decorator")
        ]
        self._decorators = []
        found = self.declare_type(name, node, body, bases=self._heritage(node))
        if node.type == "abstract_class_declaration":
            found.traits.add("abstract")
        self.annotated(found, annotations)
        self._guards(found, annotations)
        prefix: Text | None = None
        for item in annotations:
            if plain(item.name) == "controller":
                prefix = (self.annotation_text(item) if item.arguments else None) or ()
        outer, self._prefix = self._prefix, prefix
        with self.inside(found):
            pending: list[Annotation] = []
            for child in body.named_children if body else []:
                if child.type == "decorator":
                    pending.append(self._annotation(child))
                    continue
                self._decorators, pending = pending, []
                self.visit(child)
                self._decorators = []
        self._prefix = outer

    on_abstract_class_declaration = on_class_declaration
    on_class = on_class_declaration

    def _guards(self, found, annotations: list[Annotation]) -> None:
        if any(plain(item.name) == "public" for item in annotations):
            found.traits.add("anonymous")

    def on_interface_declaration(self, node: Node) -> None:
        body = node.child_by_field_name("body")
        name = self.code(node.child_by_field_name("name"))
        found = self.declare_type(name, node, body, bases=self._heritage(node))
        found.traits.add("abstract")
        with self.inside(found):
            self.children(body) if body else None

    def on_type_alias_declaration(self, node: Node) -> None:
        value = node.child_by_field_name("value")
        name = self.code(node.child_by_field_name("name"))
        is_object = value is not None and value.type == "object_type"
        found = self.declare_type(name, node, value if is_object else None, open=not is_object)
        if is_object and value:
            with self.inside(found):
                self.children(value)

    def on_enum_declaration(self, node: Node) -> None:
        body = node.child_by_field_name("body")
        with self.inside(
            self.declare_type(self.code(node.child_by_field_name("name")), node, body)
        ):
            for item in body.named_children if body else []:
                name = item.child_by_field_name("name") or item
                self.entity("field", self.code(name), item, body=self.code(item))

    def on_property_signature(self, node: Node) -> None:
        name = self._key(node.child_by_field_name("name"))
        self.declare_field(
            name,
            node,
            self.type_name(node.child_by_field_name("type")),
            wire=name,
            optional="?" in [child.type for child in node.children],
        )

    def _key(self, node: Node | None) -> str:
        text = self.text(node)
        return text[0] if text and isinstance(text[0], str) else self.code(node)

    def on_public_field_definition(self, node: Node) -> None:
        name = self._key(node.child_by_field_name("name") or node.child_by_field_name("property"))
        value = node.child_by_field_name("value")
        self._decorators = []
        if value is not None and value.type in self.lambdas:
            self._function(value, name, node)
            return
        declared = self.type_name(node.child_by_field_name("type"))
        accessibility = self.code(self.first(node, "accessibility_modifier"))
        found = self.declare_field(
            name,
            node,
            declared,
            wire=name,
            public=accessibility not in ("private", "protected"),
            value=self._constant(value),
            traits={"static"} & {child.type for child in node.children},
        )
        if not declared and value is not None:
            found.type = self.expr(value)
        self.visit(value)

    on_field_definition = on_public_field_definition

    def _constant(self, node: Node | None) -> str | None:
        text = self.text(node)
        return text[0] if text and len(text) == 1 and isinstance(text[0], str) else None

    def on_method_definition(self, node: Node) -> None:
        name = self._key(node.child_by_field_name("name"))
        if name == "constructor":
            listed = node.child_by_field_name("parameters")
            for item in listed.named_children if listed else []:
                if self.first(item, "accessibility_modifier", "readonly"):
                    self.declare_field(
                        self.code(item.child_by_field_name("pattern")),
                        item,
                        self.type_name(item.child_by_field_name("type")),
                        public=False,
                    )
        self._function(node, ".ctor" if name == "constructor" else name, node)

    def on_method_signature(self, node: Node) -> None:
        found = self.declare_function(
            self._key(node.child_by_field_name("name")),
            node,
            self.parameters(node.child_by_field_name("parameters")),
            type=type_expr(self.type_name(node.child_by_field_name("return_type"))),
        )
        kind = self.enclosing_type
        optional = "?" in [child.type for child in node.children]
        # A bodiless signature in an ordinary class is only an overload declaration.
        if kind and "abstract" in kind.traits and not optional:
            found.traits.add("abstract")

    on_abstract_method_signature = on_method_signature

    def on_function_declaration(self, node: Node) -> None:
        self._function(node, self.code(node.child_by_field_name("name")), node)

    on_generator_function_declaration = on_function_declaration

    def _function(self, node: Node, name: str, declaration: Node) -> None:
        annotations, self._decorators = self._decorators, []
        listed = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
        parameters = (
            [Parameter(self.code(listed))]
            if listed is not None and listed.type == "identifier"
            else self.parameters(listed)
        )
        returned = node.child_by_field_name("return_type")
        returns = self.type_name(returned)
        accessibility = self.code(self.first(node, "accessibility_modifier"))
        found = self.declare_function(
            name,
            declaration,
            parameters,
            type=type_expr(returns),
            public=accessibility not in ("private", "protected"),
        )
        raw = self.code(returned)
        if any(child.type == "async" for child in node.children) or "Promise<" in raw:
            found.traits.add("async")
        self.annotated(found, annotations)
        self._guards(found, annotations)
        for item in parameters:
            self.use(item.type, declaration)
        self.use(returns, declaration)
        useful = [p.type for p in parameters if p.type and value_class(p.type) == "unknown"]
        self._nest(found, annotations, useful[0] if useful else None)
        with self.inside(found, self.parameters_as_locals(parameters)):
            self._destructure_parameters(listed)
            self.visit(node.child_by_field_name("body"))

    def _nest(self, found, annotations: list[Annotation], first: str | None) -> None:
        if self._prefix is None:
            return
        for item in annotations:
            item.receiver = ("name", "nest")
        self.framework(found, annotations, self._prefix, first)

    def _destructure_parameters(self, listed: Node | None) -> None:
        for item in listed.named_children if listed else []:
            pattern = item.child_by_field_name("pattern") or item
            declared = type_expr(self.type_name(item.child_by_field_name("type")))
            if pattern.type == "object_pattern":
                self._destructure(pattern, declared or UNKNOWN)

    def _destructure(self, pattern: Node, value: Expr) -> None:
        for item in pattern.named_children:
            if item.type == "shorthand_property_identifier_pattern":
                key = local = self.code(item)
            elif item.type == "pair_pattern":
                key = self._key(item.child_by_field_name("key"))
                local = self.code(item.child_by_field_name("value"))
            elif item.type == "object_assignment_pattern":
                key = local = self.code(item.child_by_field_name("left"))
            else:
                continue
            self.read(key, item, value)
            self.bind(local, UNKNOWN if value == UNKNOWN else ("member", value, key))

    def on_variable_declarator(self, node: Node) -> None:
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name is None:
            return
        declared = self.type_name(node.child_by_field_name("type"))
        self.use(declared, node)
        top = not self.owners
        if value is not None and value.type in self.lambdas and name.type == "identifier":
            self._function(value, self.code(name), node)
            return
        required = self._required(value)
        if required and name.type == "identifier":
            self.file.names[self.code(name)] = (required, None)
            return
        if required and name.type == "object_pattern":
            for item in name.named_children:
                key = item.child_by_field_name("key") or item
                local = item.child_by_field_name("value") or item
                self.file.names[self.code(local)] = (required, self.code(key))
            return
        if name.type == "object_pattern":
            self.visit(value)
            self._destructure(name, type_expr(declared) or self.expr(value))
            return
        if name.type != "identifier":
            self.visit(value)
            return
        label = self.code(name)
        if top and value is not None and value.type == "object":
            members = [item for item in value.named_children if item.type != "comment"]
            spread = any(item.type == "spread_element" for item in members)
            found = self.declare_type(label, node, value, open=spread)
            with self.inside(found):
                self._object_members(members)
            return
        if top:
            self.entity(
                "variable",
                label,
                node,
                body="" if value is None else label,
                type=type_expr(declared) or self.expr(value),
                value=self._constant(value),
            )
        self.visit(value)
        if not top:
            self.bind(label, type_expr(declared) or self.expr(value))

    def _object_members(self, members: list[Node]) -> None:
        for item in members:
            if item.type == "method_definition":
                self.visit(item)
            elif item.type == "pair":
                key = self._key(item.child_by_field_name("key"))
                value = item.child_by_field_name("value")
                if value is not None and value.type in self.lambdas:
                    self._function(value, key, item)
                    continue
                found = self.declare_field(key, item, None, wire=key, value=self._constant(value))
                found.type = self.expr(value)
                self.visit(value)
            else:
                name = self.code(item)
                self.declare_field(name, item, None, wire=name)

    def _required(self, node: Node | None) -> str | None:
        if node is None or node.type != "call_expression":
            return None
        if self.code(node.child_by_field_name("function")) != "require":
            return None
        listed = node.child_by_field_name("arguments")
        return (
            self.specifier(listed.named_children[0]) if listed and listed.named_children else None
        )

    # --- statements ---------------------------------------------------------------

    def on_statement_block(self, node: Node) -> None:
        with self.block():
            self.children(node)

    def on_try_statement(self, node: Node) -> None:
        if node.child_by_field_name("handler"):
            self.trait("error_handling")
        self.children(node)

    def on_arrow_function(self, node: Node) -> None:
        with self.handler(node):
            self._destructure_parameters(node.child_by_field_name("parameters"))
            message = self.pending_message
            listed = node.child_by_field_name("parameters")
            if message and message[0] == node.id and listed and listed.named_children:
                first = listed.named_children[0]
                pattern = first.child_by_field_name("pattern") or first
                if pattern.type == "object_pattern":
                    self._destructure(pattern, message[1])
            self.visit(node.child_by_field_name("body"))

    on_function_expression = on_arrow_function

    # --- expressions ----------------------------------------------------------------

    def arguments(self, node: Node | None) -> list[Argument]:
        return [
            Argument(item, None, item.type == "spread_element")
            for item in (node.named_children if node else [])
            if item.type != "comment"
        ]

    def _callee(self, node: Node) -> tuple[Expr | None, str, str, Node | None]:
        target = node.child_by_field_name("function")
        if target is not None and target.type == "member_expression":
            owner = target.child_by_field_name("object")
            tail = self.code(owner).split("(", 1)[0].rsplit(".", 1)[-1]
            return self.expr(owner), tail, self.code(target.child_by_field_name("property")), owner
        return None, "", self.code(target) if target and target.type == "identifier" else "", target

    def on_call_expression(self, node: Node) -> None:
        receiver, owner_name, name, owner = self._callee(node)
        listed = node.child_by_field_name("arguments")
        args = self.arguments(listed)
        if name in c.TEST_CALLS and not owner_name and self._test(node, args):
            return
        if name:
            parent = node.parent or node
            self.invoke(
                node,
                receiver,
                owner_name,
                name,
                args,
                awaited=parent.type == "await_expression",
                dropped=parent.type == "expression_statement",
            )
        if owner is not None and owner.type != "identifier":
            self.visit(owner)
        self.visit(listed)

    def _test(self, node: Node, args: list[Argument]) -> bool:
        if len(args) < 2 or args[1].node.type not in self.lambdas:
            return False
        title = self.text(args[0].node)
        body = args[1].node
        found = self.declare_function(self.flat(title) if title else "~test", node, [])
        found.traits.add("test")
        with self.inside(found):
            self.visit(body.child_by_field_name("body"))
        return True

    def on_new_expression(self, node: Node) -> None:
        listed = node.child_by_field_name("arguments")
        name = self.code(node.child_by_field_name("constructor"))
        self.construct(name, node, self.arguments(listed) if listed else [])
        self.visit(listed)

    def _environment(self, node: Node | None) -> bool:
        return self.code(node) in ("process.env", "import.meta.env", "Deno.env")

    def on_member_expression(self, node: Node) -> None:
        owner = node.child_by_field_name("object")
        name = self.code(node.child_by_field_name("property"))
        if self._environment(owner):
            self.config(node, (name,), default=False)
            return
        if self._environment(node):
            return
        self.read(name, node, self.expr(owner))
        self.visit(owner)

    def on_subscript_expression(self, node: Node) -> None:
        if self._environment(node.child_by_field_name("object")):
            self.config(node, self.text(node.child_by_field_name("index")), default=False)
            return
        self.children(node)

    def expr(self, node: Node | None) -> Expr:
        if node is None:
            return UNKNOWN
        kind = node.type
        if kind in ("identifier", "shorthand_property_identifier"):
            return self.named(self.code(node))
        if kind == "this":
            return ("self",)
        if kind == "super":
            return ("super",)
        if kind == "member_expression":
            owner = self.expr(node.child_by_field_name("object"))
            name = self.code(node.child_by_field_name("property"))
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if kind == "new_expression":
            return type_expr(self.code(node.child_by_field_name("constructor"))) or UNKNOWN
        if kind in ("as_expression", "satisfies_expression"):
            declared = type_expr(self.type_name(node.named_children[-1]))
            if declared and self.code(node.named_children[0]).startswith("JSON.parse"):
                self.decoded.append(declared)
            return declared or UNKNOWN
        if kind in ("await_expression", "parenthesized_expression", "non_null_expression"):
            return self.expr(node.named_children[0]) if node.named_children else UNKNOWN
        if kind == "call_expression":
            receiver, _, name, _ = self._callee(node)
            args = self.arguments(node.child_by_field_name("arguments"))
            if plain(name) in c.SERIALIZE and args:
                return self.expr(args[0].node)
            if not name or receiver == UNKNOWN:
                return UNKNOWN
            return ("result", receiver, name)
        return UNKNOWN

    def text(self, node: Node | None) -> Text | None:
        if node is None:
            return None
        if node.type == "string":
            return ("".join(self.code(item) for item in node.named_children),)
        if node.type == "template_string":
            parts: list = []
            for child in node.named_children:
                if child.type == "template_substitution":
                    parts.append(
                        self.expr(child.named_children[0]) if child.named_children else UNKNOWN
                    )
                else:
                    parts.append(self.code(child))
            return tuple(parts) or ("",)
        if node.type == "parenthesized_expression" and node.named_children:
            return self.text(node.named_children[0])
        if node.type == "binary_expression":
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
        if node.type == "call_expression":
            args = self.arguments(node.child_by_field_name("arguments"))
            if plain(self._callee(node)[2]) in c.SERIALIZE and args:
                return self.shape(args[0].node)
        if node.type != "object":
            return None
        found: dict[str, tuple[Node, str]] = {}
        for item in node.named_children:
            if item.type == "pair":
                value = item.child_by_field_name("value")
                assert value
                key = self._key(item.child_by_field_name("key"))
                found[key] = (value, GUESS.get(value.type, "unknown"))
            elif item.type == "shorthand_property_identifier":
                found[self.code(item)] = (item, "unknown")
            elif item.type == "spread_element":
                found["..."] = (item, "unknown")
        return found or None

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        single = node.child_by_field_name("parameter")
        if single is not None:
            return [(self.code(single), None)]
        listed = self.parameters(node.child_by_field_name("parameters"))
        return [(item.name, None if item.type == "any" else item.type) for item in listed]

    def type_name(self, node: Node | None) -> str | None:
        if node is None:
            return None
        if node.type in ("type_annotation", "parenthesized_type", "readonly_type"):
            return self.type_name(node.named_children[0]) if node.named_children else None
        if node.type == "array_type":
            return f"{self.type_name(node.named_children[0]) or 'object'}[]"
        if node.type == "generic_type":
            name = self.code(node.child_by_field_name("name"))
            args = node.child_by_field_name("type_arguments")
            return unwrap(name, [self.type_name(n) for n in args.named_children] if args else [])
        if node.type == "union_type":
            options = [
                item for item in node.named_children if self.code(item) not in ("null", "undefined")
            ]
            return self.type_name(options[0]) if len(options) == 1 else None
        if node.type in ("type_identifier", "nested_type_identifier", "predefined_type"):
            name = self.code(node)
            return None if name in ("void", "unknown", "never", "object") else name
        return None


class Tsx(TypeScript):
    extensions = (".tsx",)
    grammar = Language(tree_sitter_typescript.language_tsx())


class JavaScript(TypeScript):
    language = "javascript"
    extensions = (".js", ".jsx", ".mjs", ".cjs")
    grammar = Language(tree_sitter_javascript.language())

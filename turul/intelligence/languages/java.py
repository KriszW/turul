"""Java syntax."""

from __future__ import annotations

import tree_sitter_java
from tree_sitter import Language, Node

from .. import conventions as c
from ..conventions import plain
from ..model import UNKNOWN, Expr, Parameter, Text
from .base import Annotation, Argument, Walker, type_expr, value_class
from .csharp import unwrap


class Java(Walker):
    language = "java"
    extensions = (".java",)
    grammar = Language(tree_sitter_java.language())
    lambdas = frozenset({"lambda_expression"})

    def module(self) -> str:
        return ""

    # --- files ----------------------------------------------------------------

    def on_package_declaration(self, node: Node) -> None:
        self.file.module = self.code(node.named_children[-1])

    def on_import_declaration(self, node: Node) -> None:
        name = self.code(self.first(node, "scoped_identifier", "identifier"))
        static = any(child.type == "static" for child in node.children)
        if self.first(node, "asterisk"):
            if not static:
                self.file.scopes.append(name)
            return
        module, _, member = name.rpartition(".")
        if static:
            package, _, owner = module.rpartition(".")
            self.file.names[member] = (package, f"{owner}.{member}")
        else:
            self.file.names[member] = (module, member)

    # --- declarations ------------------------------------------------------------

    def annotations(self, node: Node) -> list[Annotation]:
        found = []
        for group in self.find(node, "modifiers"):
            for item in self.find(group, "annotation", "marker_annotation"):
                args = []
                listed = item.child_by_field_name("arguments")
                for argument in listed.named_children if listed else []:
                    if argument.type == "element_value_pair":
                        value = argument.child_by_field_name("value")
                        key = self.code(argument.child_by_field_name("key"))
                    else:
                        value, key = argument, None
                    if value is not None and value.type == "element_value_array_initializer":
                        value = value.named_children[0] if value.named_children else None
                    if value is not None:
                        args.append(Argument(value, key))
                name = self.code(item.child_by_field_name("name")).rsplit(".", 1)[-1]
                found.append(Annotation(name, args, None, item))
        return found

    def modifiers(self, node: Node) -> set[str]:
        return {child.type for group in self.find(node, "modifiers") for child in group.children}

    def parameters(self, node: Node | None) -> list[Parameter]:
        found = []
        for item in node.named_children if node else []:
            if item.type == "formal_parameter":
                name = self.code(item.child_by_field_name("name"))
                found.append(Parameter(name, self.type_name(item.child_by_field_name("type"))))
            elif item.type == "spread_parameter":
                declared = self.first(item, "variable_declarator")
                found.append(Parameter(self.code(declared), None, False, variadic=True))
        return found

    def wire_name(self, node: Node) -> str | None:
        for item in self.annotations(node):
            if plain(item.name) in c.WIRE_NAMES:
                text = self.annotation_text(item, "value")
                if text and isinstance(text[0], str):
                    return text[0]
        return None

    def _type(self, node: Node) -> None:
        name = self.code(node.child_by_field_name("name"))
        body = node.child_by_field_name("body")
        bases = []
        stack = self.find(node, "superclass", "super_interfaces", "extends_interfaces")
        while stack:
            item = stack.pop()
            if item.type in ("type_identifier", "scoped_type_identifier"):
                bases.append(self.code(item))
            elif item.type != "type_arguments":
                stack += item.named_children
        annotations = self.annotations(node)
        listed = node.child_by_field_name("parameters")
        parameters = self.parameters(listed) if listed else None
        found = self.declare_type(
            name,
            node,
            body,
            bases=bases,
            parameters=parameters,
            public="private" not in self.modifiers(node),
        )
        if node.type == "record_declaration":
            found.traits.add("record")
        if node.type == "interface_declaration" or "abstract" in self.modifiers(node):
            found.traits.add("abstract")
        if {plain(item.name) for item in annotations} & {"data", "getter", "value", "builder"}:
            found.traits.add("accessors")
        self.annotated(found, annotations)
        prefix: Text = ()
        for item in annotations:
            if plain(item.name) in c.ROUTE_PREFIXES and item.arguments:
                prefix = self.annotation_text(item, "value", "path") or ()
        outer, self._prefix = self._prefix, prefix
        with self.inside(found):
            for item in listed.named_children if listed else []:
                if item.type == "formal_parameter":
                    self.declare_field(
                        self.code(item.child_by_field_name("name")),
                        item,
                        self.type_name(item.child_by_field_name("type")),
                        wire=self.wire_name(item),
                    )
            if body:
                self.children(body)
        self._prefix = outer

    _prefix: Text = ()
    on_class_declaration = _type
    on_record_declaration = _type
    on_interface_declaration = _type

    def on_enum_declaration(self, node: Node) -> None:
        body = node.child_by_field_name("body")
        found = self.declare_type(self.code(node.child_by_field_name("name")), node, body)
        with self.inside(found):
            for item in body.named_children if body else []:
                if item.type == "enum_constant":
                    name = self.code(item.child_by_field_name("name"))
                    self.entity("field", name, item, body=name)
                else:
                    self.children(item)

    def _function(self, node: Node) -> None:
        is_constructor = node.type == "constructor_declaration"
        parameters = self.parameters(node.child_by_field_name("parameters"))
        returns = self.type_name(node.child_by_field_name("type"))
        modifiers = self.modifiers(node)
        found = self.declare_function(
            ".ctor" if is_constructor else self.code(node.child_by_field_name("name")),
            node,
            parameters,
            type=type_expr(returns),
            public="private" not in modifiers,
        )
        kind = self.enclosing_type
        if node.child_by_field_name("body") is None and kind and "abstract" in kind.traits:
            found.traits.add("abstract")
        if "synchronized" in modifiers:
            found.traits.add("lock")
        annotations = self.annotations(node)
        self.annotated(found, annotations)
        for item in parameters:
            self.use(item.type, node)
        self.use(returns, node)
        useful = [p.type for p in parameters if p.type and value_class(p.type) == "unknown"]
        for item in annotations:
            if plain(item.name) == "requestmapping":
                verb = next((a for a in item.arguments if a.name == "method"), None)
                method = (
                    plain(self.code(verb.node)).removeprefix("requestmethod") if verb else "any"
                )
                path = self.annotation_text(item, "value", "path")
                self.endpoint(node, method.upper(), path, prefix=self._prefix, container=found)
        self.framework(found, annotations, self._prefix, useful[0] if useful else None)
        with self.inside(found, self.parameters_as_locals(parameters)):
            self.visit(node.child_by_field_name("body"))

    on_method_declaration = _function
    on_constructor_declaration = _function

    def on_field_declaration(self, node: Node) -> None:
        declared = self.type_name(node.child_by_field_name("type"))
        modifiers = self.modifiers(node)
        for item in self.annotations(node):
            if plain(item.name) == "value" and item.arguments:
                text = self.text(item.arguments[0].node)
                if text and isinstance(text[0], str) and text[0].startswith("${"):
                    key, separator, _ = text[0][2:].rstrip("}").partition(":")
                    self.config(node, (key,), default=bool(separator))
        for item in node.children_by_field_name("declarator"):
            value = item.child_by_field_name("value")
            self.declare_field(
                self.code(item.child_by_field_name("name")),
                node,
                declared,
                wire=self.wire_name(node),
                public="private" not in modifiers,
                value=self._constant(value) if "final" in modifiers else None,
                traits={"static"} & modifiers,
            )
            self.visit(value)

    def _constant(self, node: Node | None) -> str | None:
        text = self.text(node)
        return text[0] if text and len(text) == 1 and isinstance(text[0], str) else None

    # --- statements ---------------------------------------------------------------

    def on_local_variable_declaration(self, node: Node) -> None:
        declared = self.type_name(node.child_by_field_name("type"))
        self.use(declared, node)
        for item in node.children_by_field_name("declarator"):
            value = item.child_by_field_name("value")
            self.visit(value)
            self.bind(
                self.code(item.child_by_field_name("name")),
                type_expr(declared) or self.expr(value),
            )

    def on_enhanced_for_statement(self, node: Node) -> None:
        self.visit(node.child_by_field_name("value"))
        declared = type_expr(self.type_name(node.child_by_field_name("type")))
        with self.block({self.code(node.child_by_field_name("name")): declared or UNKNOWN}):
            self.visit(node.child_by_field_name("body"))

    def on_block(self, node: Node) -> None:
        with self.block():
            self.children(node)

    def on_synchronized_statement(self, node: Node) -> None:
        self.trait("lock")
        self.children(node)

    def on_try_statement(self, node: Node) -> None:
        if self.first(node, "catch_clause"):
            self.trait("error_handling")
        self.children(node)

    on_try_with_resources_statement = on_try_statement

    def on_lambda_expression(self, node: Node) -> None:
        with self.handler(node):
            self.visit(node.child_by_field_name("body"))

    # --- expressions ----------------------------------------------------------------

    def arguments(self, node: Node | None) -> list[Argument]:
        return [
            Argument(item)
            for item in (node.named_children if node else [])
            if item.type not in self.comments
        ]

    def on_method_invocation(self, node: Node) -> None:
        owner = node.child_by_field_name("object")
        name = self.code(node.child_by_field_name("name"))
        listed = node.child_by_field_name("arguments")
        args = self.arguments(listed)
        tail = self.code(owner).split("(", 1)[0].rsplit(".", 1)[-1]
        self.visit(owner)
        if name == "readValue" and len(args) > 1 and args[1].node.type == "class_literal":
            self.decoded.append(
                type_expr(self.type_name(args[1].node.named_children[0])) or UNKNOWN
            )
        if name == "uri" and args and owner is not None and owner.type == "method_invocation":
            verb = self.code(owner.child_by_field_name("name"))
            if verb in c.VERBS:
                self.request(node, verb.upper(), self.text(args[0].node))
        parent = node.parent or node
        self.invoke(
            node,
            self.expr(owner) if owner else None,
            tail,
            name,
            args,
            dropped=parent.type == "expression_statement",
        )
        if name == "exchange" and len(args) > 1:
            verb = plain(self.code(args[1].node)).removeprefix("httpmethod").upper()
            self.request(node, verb, self.text(args[0].node))
        self.visit(listed)

    def on_object_creation_expression(self, node: Node) -> None:
        listed = node.child_by_field_name("arguments")
        if name := self.type_name(node.child_by_field_name("type")):
            self.construct(name, node, self.arguments(listed))
        self.visit(listed)
        self.visit(self.first(node, "class_body"))

    def on_field_access(self, node: Node) -> None:
        owner = node.child_by_field_name("object")
        self.read(self.code(node.child_by_field_name("field")), node, self.expr(owner))
        self.visit(owner)

    def expr(self, node: Node | None) -> Expr:
        if node is None:
            return UNKNOWN
        if node.type == "identifier":
            return self.named(self.code(node))
        if node.type == "this":
            return ("self",)
        if node.type == "super":
            return ("super",)
        if node.type == "field_access":
            owner = self.expr(node.child_by_field_name("object"))
            name = self.code(node.child_by_field_name("field"))
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if node.type == "object_creation_expression":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if node.type == "cast_expression":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if node.type == "parenthesized_expression" and node.named_children:
            return self.expr(node.named_children[0])
        if node.type == "method_reference" and node.named_children:
            owner = self.expr(node.named_children[0])
            name = self.code(node.named_children[-1])
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if node.type == "method_invocation":
            owner = node.child_by_field_name("object")
            name = self.code(node.child_by_field_name("name"))
            args = self.arguments(node.child_by_field_name("arguments"))
            if plain(name) in c.SERIALIZE and args:
                return self.expr(args[0].node)
            receiver = self.expr(owner) if owner else None
            return UNKNOWN if receiver == UNKNOWN else ("result", receiver, name)
        return UNKNOWN

    def text(self, node: Node | None) -> Text | None:
        if node is None:
            return None
        if node.type == "string_literal":
            return ("".join(self.code(item) for item in node.named_children),)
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

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        listed = node.child_by_field_name("parameters")
        if listed is None:
            return []
        if listed.type == "formal_parameters":
            return [(item.name, item.type) for item in self.parameters(listed)]
        names = listed.named_children if listed.type == "inferred_parameters" else [listed]
        return [(self.code(item), None) for item in names]

    def type_name(self, node: Node | None) -> str | None:
        if node is None or node.type == "void_type":
            return None
        if node.type == "array_type":
            return f"{self.type_name(node.child_by_field_name('element')) or 'object'}[]"
        if node.type == "generic_type":
            args = self.first(node, "type_arguments")
            return unwrap(
                self.code(node.named_children[0]),
                [self.type_name(item) for item in args.named_children] if args else [],
            )
        name = self.code(node)
        return None if name in ("var", "Object", "?") else name

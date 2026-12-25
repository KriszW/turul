"""Go syntax."""

from __future__ import annotations

import re

import tree_sitter_go
from tree_sitter import Language, Node

from .. import conventions as c
from ..conventions import plain
from ..model import UNKNOWN, Expr, Parameter, Text
from .base import Argument, Walker, type_expr, value_class

TAG = re.compile(r'json:"([^",]*)(,[^"]*)?"')


class Go(Walker):
    language = "go"
    extensions = (".go",)
    grammar = Language(tree_sitter_go.language())
    lambdas = frozenset({"func_literal"})

    def module(self) -> str:
        """The import path: the nearest go.mod's module name plus the directory."""
        folder = self.path.rpartition("/")[0]
        root = max(
            (
                item
                for item in self.settings
                if item.startswith("go:")
                and (folder + "/").startswith(item[3:] + "/" if item[3:] else "")
            ),
            key=len,
            default=None,
        )
        if root is None:
            return folder or "main"
        inner = folder[len(root) - 3 :].strip("/")
        return "/".join(filter(None, [self.settings[root], inner]))

    # --- files ----------------------------------------------------------------

    def on_import_spec(self, node: Node) -> None:
        text = self.text(node.child_by_field_name("path"))
        if not text or not isinstance(text[0], str):
            return
        name = self.code(node.child_by_field_name("name")) or text[0].rsplit("/", 1)[-1]
        self.file.names[name] = (text[0], None)

    # --- declarations ------------------------------------------------------------

    def parameters(self, node: Node | None) -> list[Parameter]:
        found = []
        for item in node.named_children if node else []:
            if item.type not in ("parameter_declaration", "variadic_parameter_declaration"):
                continue
            declared = self.type_name(item.child_by_field_name("type"))
            variadic = item.type == "variadic_parameter_declaration"
            for name in item.children_by_field_name("name") or [None]:
                found.append(
                    Parameter(
                        self.code(name) or "_",
                        None if variadic else declared,
                        not variadic,
                        variadic,
                    )
                )
        return found

    def on_type_spec(self, node: Node) -> None:
        name = self.code(node.child_by_field_name("name"))
        kind = node.child_by_field_name("type")
        inner = kind.named_children[0] if kind is not None and kind.named_children else None
        members = (
            kind if kind is not None and kind.type in ("struct_type", "interface_type") else None
        )
        found = self.declare_type(
            name, node, members, public=name[:1].isupper(), open=members is None
        )
        if members is None:
            return
        with self.inside(found):
            if members.type == "struct_type":
                for item in inner.named_children if inner else []:
                    self._field(item, found)
            else:
                for item in members.named_children:
                    if item.type in ("method_elem", "method_spec"):
                        self.declare_function(
                            self.code(item.child_by_field_name("name")),
                            item,
                            self.parameters(item.child_by_field_name("parameters")),
                            type=type_expr(self._returns(item)),
                        )
                    elif item.type == "type_elem":
                        found.bases.append(self.code(item))

    def _field(self, node: Node, owner) -> None:
        if node.type != "field_declaration":
            return
        declared = self.type_name(node.child_by_field_name("type"))
        names = node.children_by_field_name("name")
        if not names and declared:
            owner.bases.append(declared)
            return
        tag = TAG.search(self.code(node.child_by_field_name("tag")))
        for item in names:
            name = self.code(item)
            self.declare_field(
                name,
                node,
                declared,
                wire=(tag.group(1) or name) if tag else None,
                public=name[:1].isupper(),
                optional=bool(tag and tag.group(2) and "omitempty" in tag.group(2)),
            )

    def _returns(self, node: Node) -> str | None:
        result = node.child_by_field_name("result")
        if result is not None and result.type == "parameter_list":
            first = self.first(result, "parameter_declaration")
            return self.type_name(first.child_by_field_name("type")) if first else None
        name = self.type_name(result)
        return None if name == "error" else name

    def on_function_declaration(self, node: Node) -> None:
        self._function(node, None)

    def on_method_declaration(self, node: Node) -> None:
        receiver = self.parameters(node.child_by_field_name("receiver"))
        self._function(node, receiver[0] if receiver else None)

    def _function(self, node: Node, receiver: Parameter | None) -> None:
        parameters = self.parameters(node.child_by_field_name("parameters"))
        name = self.code(node.child_by_field_name("name"))
        returns = self._returns(node)
        found = self.declare_function(
            f"{receiver.type}.{name}" if receiver and receiver.type else name,
            node,
            parameters,
            type=type_expr(returns),
            public=name[:1].isupper(),
        )
        if receiver and receiver.type:
            # Methods may live in another file than their type.
            found.name = name
            found.container = f"{self.file.module}::{receiver.type}"
        if name.startswith("Test") and [p.type for p in parameters] == ["testing.T"]:
            found.traits.add("test")
        for item in parameters:
            self.use(item.type, node)
        self.use(returns, node)
        names = self.parameters_as_locals(parameters)
        if receiver:
            names[receiver.name] = type_expr(receiver.type) or UNKNOWN
        with self.inside(found, names):
            self.visit(node.child_by_field_name("body"))

    def on_const_spec(self, node: Node) -> None:
        self._variables(node)

    on_var_spec = on_const_spec

    def _variables(self, node: Node) -> None:
        declared = type_expr(self.type_name(node.child_by_field_name("type")))
        listed = node.child_by_field_name("value")
        values = listed.named_children if listed else []
        for index, item in enumerate(node.children_by_field_name("name")):
            value = values[index] if index < len(values) else None
            name = self.code(item)
            found = declared or self.expr(value)
            if self.owners:
                self.bind(name, found)
            else:
                text = self.text(value)
                fixed = text[0] if text and len(text) == 1 and isinstance(text[0], str) else None
                self.entity(
                    "variable",
                    name,
                    node,
                    type=found,
                    value=fixed,
                    body=name,
                    public=name[:1].isupper(),
                )
        self.visit(listed)

    # --- statements ---------------------------------------------------------------

    def on_short_var_declaration(self, node: Node) -> None:
        right = node.child_by_field_name("right")
        left = node.child_by_field_name("left")
        self.visit(right)
        values = right.named_children if right else []
        names = left.named_children if left else []
        for index, item in enumerate(names):
            value = values[index] if index < len(values) else None
            self.bind(self.code(item), self.expr(value))

    def on_block(self, node: Node) -> None:
        with self.block():
            self.children(node)

    def on_if_statement(self, node: Node) -> None:
        condition = self.code(node.child_by_field_name("condition"))
        if re.search(r"\berr\w*\s*!=\s*nil", condition):
            self.trait("error_handling")
        with self.block():
            self.children(node)

    def on_func_literal(self, node: Node) -> None:
        with self.handler(node):
            self.visit(node.child_by_field_name("body"))

    # --- expressions ----------------------------------------------------------------

    def arguments(self, node: Node | None) -> list[Argument]:
        listed = [n for n in (node.named_children if node else []) if n.type != "comment"]
        # f(g()) may pass several results, and f(xs...) an unknown number.
        spread = len(listed) == 1 and listed[0].type == "call_expression"
        return [Argument(n, None, spread or n.type == "variadic_argument") for n in listed]

    def _callee(self, node: Node) -> tuple[Expr | None, str, str, Node | None]:
        target = node.child_by_field_name("function")
        if target is not None and target.type == "selector_expression":
            owner = target.child_by_field_name("operand")
            tail = self.code(owner).split("(", 1)[0].rsplit(".", 1)[-1]
            return self.expr(owner), tail, self.code(target.child_by_field_name("field")), owner
        return None, "", self.code(target) if target and target.type == "identifier" else "", target

    def on_call_expression(self, node: Node) -> None:
        receiver, owner_name, name, owner = self._callee(node)
        listed = node.child_by_field_name("arguments")
        args = self.arguments(listed)
        if name == "Unmarshal" and len(args) > 1:
            self.decoded.append(self.expr(args[1].node))
        if name:
            parent = node.parent or node
            self.invoke(
                node,
                receiver,
                owner_name,
                name,
                args,
                dropped=parent.type == "expression_statement",
            )
        if owner is not None and owner.type != "identifier":
            self.visit(owner)
        self.visit(listed)

    def on_selector_expression(self, node: Node) -> None:
        owner = node.child_by_field_name("operand")
        self.read(self.code(node.child_by_field_name("field")), node, self.expr(owner))
        self.visit(owner)

    def on_composite_literal(self, node: Node) -> None:
        name = self.type_name(node.child_by_field_name("type"))
        body = node.child_by_field_name("body")
        if name and value_class(name) == "unknown":
            self.refer("construct", name, node, receiver=type_expr(name))
        for item in body.named_children if body else []:
            if item.type == "keyed_element":
                key = item.child_by_field_name("key")
                if name and key is not None and value_class(name) == "unknown":
                    self.refer("read", self.code(key), item, receiver=type_expr(name), write=True)
                self.visit(item.child_by_field_name("value"))
            else:
                self.visit(item)

    def expr(self, node: Node | None) -> Expr:
        if node is None:
            return UNKNOWN
        if node.type == "identifier":
            return self.named(self.code(node))
        if node.type == "selector_expression":
            owner = self.expr(node.child_by_field_name("operand"))
            name = self.code(node.child_by_field_name("field"))
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if node.type == "composite_literal":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if node.type == "unary_expression":
            return self.expr(node.child_by_field_name("operand"))
        if node.type == "parenthesized_expression" and node.named_children:
            return self.expr(node.named_children[0])
        if node.type == "type_assertion_expression":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if node.type == "call_expression":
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
        if node.type in ("interpreted_string_literal", "raw_string_literal"):
            inner = node.named_children
            return ("".join(self.code(n) for n in inner) if inner else self.code(node).strip('"`'),)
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
        if node.type == "call_expression" and self.code(node).startswith("fmt.Sprintf("):
            args = self.arguments(node.child_by_field_name("arguments"))
            text = self.text(args[0].node) if args else None
            if text and isinstance(text[0], str):
                parts = re.split(r"%[+#]?[a-z]", text[0])
                joined: list = [parts[0]]
                for part in parts[1:]:
                    joined += [UNKNOWN, part]
                return tuple(part for part in joined if part != "")
        return None

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        return [
            (item.name, item.type)
            for item in self.parameters(node.child_by_field_name("parameters"))
        ]

    def type_name(self, node: Node | None) -> str | None:
        if node is None:
            return None
        if node.type == "pointer_type":
            return self.type_name(node.named_children[0])
        if node.type in ("slice_type", "array_type"):
            return f"{self.type_name(node.child_by_field_name('element')) or 'object'}[]"
        if node.type == "map_type":
            return "map"
        if node.type == "generic_type":
            return self.code(node.child_by_field_name("type"))
        if node.type in ("type_identifier", "qualified_type"):
            return self.code(node)
        return None

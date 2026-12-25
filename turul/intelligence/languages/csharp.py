"""C# syntax."""

from __future__ import annotations

import tree_sitter_c_sharp
from tree_sitter import Language, Node

from .. import conventions as c
from ..conventions import plain
from ..model import UNKNOWN, Expr, Parameter, Text
from .base import Annotation, Argument, Walker, type_expr, value_class


class CSharp(Walker):
    language = "csharp"
    extensions = (".cs",)
    grammar = Language(tree_sitter_c_sharp.language())
    lambdas = frozenset({"lambda_expression", "anonymous_method_expression"})

    def module(self) -> str:
        return ""

    # --- files ----------------------------------------------------------------

    def on_using_directive(self, node: Node) -> None:
        alias = node.child_by_field_name("name")
        target = [n for n in node.named_children if not alias or n.id != alias.id]
        if not target:
            return
        name = self.code(target[-1])
        if alias:
            module, _, member = name.rpartition(".")
            self.file.names[self.code(alias)] = (module, member)
        elif self.code(node).startswith("global"):
            self.file.globals.append(name)
        else:
            self.file.scopes.append(name)

    def _enter_namespace(self, node: Node) -> None:
        name = self.code(node.child_by_field_name("name"))
        self.file.module = f"{self.file.module}.{name}".lstrip(".")
        parts = self.file.module.split(".")
        self.file.scopes += [".".join(parts[:n]) for n in range(len(parts), 0, -1)]

    def on_namespace_declaration(self, node: Node) -> None:
        outer = self.file.module
        self._enter_namespace(node)
        self.children(node.child_by_field_name("body") or node)
        self.file.module = outer or self.file.module

    def on_file_scoped_namespace_declaration(self, node: Node) -> None:
        self._enter_namespace(node)
        self.children(node, [node.child_by_field_name("name")])

    # --- declarations ------------------------------------------------------------

    def annotations(self, node: Node) -> list[Annotation]:
        found = []
        for group in self.find(node, "attribute_list"):
            for item in self.find(group, "attribute"):
                name = self.code(item.child_by_field_name("name")).rsplit(".", 1)[-1]
                args = []
                for listed in self.find(item, "attribute_argument_list"):
                    for argument in self.find(listed, "attribute_argument"):
                        values = argument.named_children
                        key = self.code(values[0]) if len(values) > 1 else None
                        args.append(Argument(values[-1], key))
                found.append(Annotation(name.removesuffix("Attribute"), args, None, item))
        return found

    def modifiers(self, node: Node) -> set[str]:
        return {self.code(item) for item in self.find(node, "modifier")}

    def wire_name(self, node: Node) -> str | None:
        for item in self.annotations(node):
            if plain(item.name) in c.WIRE_NAMES:
                text = self.annotation_text(item, "Name", "PropertyName")
                if text and isinstance(text[0], str):
                    return text[0]
        return None

    def parameters(self, node: Node | None) -> list[Parameter]:
        found: list[Parameter] = []
        if node is None:
            return found
        for item in self.find(node, "parameter"):
            name = self.code(item.child_by_field_name("name"))
            optional = self.code(item).rfind("=") > self.code(item).find(name) >= 0
            declared = self.type_name(item.child_by_field_name("type"))
            found.append(Parameter(name, declared, not optional))
        if any(child.type == "params" for child in node.children):
            name = node.child_by_field_name("name")
            found.append(Parameter(self.code(name), None, False, variadic=True))
        return found

    def _type(self, node: Node) -> None:
        name = self.code(node.child_by_field_name("name"))
        body = node.child_by_field_name("body")
        modifiers = self.modifiers(node)
        listed = self.first(node, "parameter_list")
        bases = self.first(node, "base_list")
        annotations = self.annotations(node)
        names, consumed = [], []
        for base in bases.named_children if bases else []:
            if base.type == "argument_list":
                continue
            if base.type == "primary_constructor_base_type":
                base = base.named_children[0]
            if base.type == "generic_name":
                short = self.code(base.named_children[0])
                if plain(short) in c.TYPED_CONSUMERS:
                    consumed += [
                        self.type_name(item) for item in base.named_children[1].named_children
                    ]
                names.append(short)
            else:
                names.append(self.code(base))
        parameters = self.parameters(listed)
        found = self.declare_type(
            name,
            node,
            body,
            bases=names,
            public="public" in modifiers or "internal" not in modifiers,
            parameters=parameters if listed else None,
        )
        self.annotated(found, annotations)
        # Another part of a partial type may be generated at build time.
        found.open = "partial" in modifiers
        if node.type == "record_declaration":
            found.traits.add("record")
        if node.type == "interface_declaration" or "abstract" in modifiers:
            found.traits.add("abstract")
        prefix: Text = ()
        for item in annotations:
            if plain(item.name) == "route":
                prefix = self.annotation_text(item) or ()
        controller = name.removesuffix("Controller").lower()
        prefix = tuple(
            part.replace("[controller]", controller) if isinstance(part, str) else part
            for part in prefix
        )
        with self.inside(found):
            for item, node_ in zip(
                parameters, self.find(listed, "parameter") if listed else [], strict=False
            ):
                self.declare_field(
                    item.name,
                    node_,
                    item.type,
                    wire=self.wire_name(node_),
                    public=node.type == "record_declaration",
                    optional=not item.required,
                )
            for type_name in consumed:
                if type_name:
                    self.refer("subscribe", type_name, node, payload=type_expr(type_name))
            outer, self._prefix = self._prefix, prefix
            if body:
                self.children(body)
            self._prefix = outer

    _prefix: Text = ()
    on_class_declaration = _type
    on_struct_declaration = _type
    on_record_declaration = _type
    on_interface_declaration = _type

    def on_enum_declaration(self, node: Node) -> None:
        body = node.child_by_field_name("body")
        found = self.declare_type(self.code(node.child_by_field_name("name")), node, body)
        with self.inside(found):
            for item in self.find(body, "enum_member_declaration") if body else []:
                name = self.code(item.child_by_field_name("name"))
                self.entity("field", name, item, body=name)

    def _function(self, node: Node) -> None:
        is_constructor = node.type == "constructor_declaration"
        name = ".ctor" if is_constructor else self.code(node.child_by_field_name("name"))
        parameters = self.parameters(node.child_by_field_name("parameters"))
        modifiers = self.modifiers(node)
        returns = self.type_name(
            node.child_by_field_name("returns") or node.child_by_field_name("type")
        )
        kind = self.enclosing_type
        found = self.declare_function(
            name,
            node,
            parameters,
            type=type_expr(returns),
            public=bool(modifiers & {"public", "internal", "protected"}) or not modifiers,
        )
        if node.child_by_field_name("body") is None and kind and "abstract" in kind.traits:
            found.traits.add("abstract")
        raw = self.code(node.child_by_field_name("returns"))
        if "async" in modifiers or raw.startswith(("Task", "ValueTask")):
            found.traits.add("async")
        if "static" in modifiers and self.code(node.child_by_field_name("parameters")).startswith(
            "(this "
        ):
            found.traits.add("extension")
        annotations = self.annotations(node)
        self.annotated(found, annotations)
        for item in parameters:
            self.use(item.type, node)
        self.use(returns, node)
        useful = [p.type for p in parameters if p.type and value_class(p.type) == "unknown"]
        self._routes(found, annotations, useful[0] if useful else None)
        with self.inside(found, self.parameters_as_locals(parameters)):
            self.children(
                node,
                [
                    node.child_by_field_name("name"),
                    node.child_by_field_name("returns"),
                    node.child_by_field_name("parameters"),
                    *self.find(node, "attribute_list"),
                ],
            )
        if kind and is_constructor:
            kind.traits.add("constructed")

    def _routes(self, found, annotations: list[Annotation], first: str | None) -> None:
        def absolute(item: Annotation) -> bool:
            text = self.annotation_text(item) if item.arguments else None
            return bool(text and self.flat(text).startswith(("/", "~/")))

        rooted = [item for item in annotations if absolute(item)]
        self.framework(found, rooted, (), first)
        rest = [item for item in annotations if item not in rooted]
        self.framework(found, rest, self._prefix, first)

    on_method_declaration = _function
    on_constructor_declaration = _function
    on_local_function_statement = _function

    def on_property_declaration(self, node: Node) -> None:
        value = node.child_by_field_name("value")
        declared = self.type_name(node.child_by_field_name("type"))
        modifiers = self.modifiers(node)
        self.declare_field(
            self.code(node.child_by_field_name("name")),
            node,
            declared,
            wire=self.wire_name(node),
            public="public" in modifiers or not modifiers,
            optional="required" not in modifiers,
            value=self._constant(value),
            traits={"static"} & modifiers,
        )
        self.visit(node.child_by_field_name("accessors"))
        self.visit(value)

    def _constant(self, node: Node | None) -> str | None:
        if node is not None and node.type == "arrow_expression_clause":
            node = node.named_children[0]
        text = self.text(node)
        return text[0] if text and len(text) == 1 and isinstance(text[0], str) else None

    def on_field_declaration(self, node: Node) -> None:
        listed = self.first(node, "variable_declaration")
        if listed is None:
            return
        modifiers = self.modifiers(node)
        declared = self.type_name(listed.child_by_field_name("type"))
        for item in self.find(listed, "variable_declarator"):
            value = item.named_children[-1] if len(item.named_children) > 1 else None
            fixed = modifiers & {"const", "readonly"}
            self.declare_field(
                self.code(item.child_by_field_name("name")),
                node,
                declared,
                public=bool(modifiers & {"public", "internal", "protected"}),
                value=self._constant(value) if fixed else None,
                traits={"static"} & modifiers | ({"static"} if "const" in modifiers else set()),
            )
            self.visit(value)

    # --- statements ---------------------------------------------------------------

    def on_variable_declaration(self, node: Node) -> None:
        declared = self.type_name(node.child_by_field_name("type"))
        self.use(declared, node)
        for item in self.find(node, "variable_declarator"):
            value = item.named_children[-1] if len(item.named_children) > 1 else None
            if value is not None and value.type == "implicit_object_creation_expression":
                if declared:
                    self._create(value, declared)
            else:
                self.visit(value)
            self.bind(
                self.code(item.child_by_field_name("name")),
                type_expr(declared) or (self.expr(value) if value else UNKNOWN),
            )

    def on_foreach_statement(self, node: Node) -> None:
        self.visit(node.child_by_field_name("right"))
        declared = self.type_name(node.child_by_field_name("type"))
        name = self.code(node.child_by_field_name("left"))
        with self.block({name: type_expr(declared) or UNKNOWN}):
            self.visit(node.child_by_field_name("body"))

    def on_block(self, node: Node) -> None:
        with self.block():
            self.children(node)

    def on_lock_statement(self, node: Node) -> None:
        self.trait("lock")
        self.children(node)

    def on_try_statement(self, node: Node) -> None:
        if self.first(node, "catch_clause"):
            self.trait("error_handling")
        self.children(node)

    def on_lambda_expression(self, node: Node) -> None:
        with self.handler(node):
            self.visit(node.child_by_field_name("body"))

    # --- expressions ----------------------------------------------------------------

    def arguments(self, node: Node | None) -> list[Argument]:
        found = []
        for item in self.find(node, "argument") if node else []:
            name = item.child_by_field_name("name")
            values = [n for n in item.named_children if not name or n.id != name.id]
            if values:
                found.append(Argument(values[-1], self.code(name) or None))
        return found

    def _callee(self, node: Node) -> tuple[Expr | None, str, str, Node | None]:
        """Receiver expression, receiver name, member name and receiver node."""
        target = node.child_by_field_name("function")
        if target is None:
            return None, "", "", None
        if target.type == "member_access_expression":
            owner = target.child_by_field_name("expression")
            name = target.child_by_field_name("name")
            return self.expr(owner), self._tail(owner), self._bare(name), owner
        if target.type == "member_binding_expression":
            owner = self._condition(node)
            return self.expr(owner), self._tail(owner), self._bare(target.named_children[0]), None
        return None, "", self._bare(target), None

    def _condition(self, node: Node) -> Node | None:
        parent = node.parent
        while parent and parent.type != "conditional_access_expression":
            parent = parent.parent
        return parent.child_by_field_name("condition") if parent else None

    def _bare(self, node: Node | None) -> str:
        if node is not None and node.type == "generic_name":
            node = node.named_children[0]
        return self.code(node)

    def _tail(self, node: Node | None) -> str:
        return self.code(node).rsplit(".", 1)[-1] if node else ""

    def on_invocation_expression(self, node: Node) -> None:
        receiver, owner_name, name, owner = self._callee(node)
        arguments = node.child_by_field_name("arguments")
        self.visit(owner)
        parent = node.parent
        while parent and parent.type in (
            "member_access_expression",
            "conditional_access_expression",
        ):
            parent = parent.parent
        if (
            parent
            and parent.type == "invocation_expression"
            and "ConfigureAwait" in self.code(parent)
        ):
            parent = parent.parent
        parent = parent or node
        generic = (node.child_by_field_name("function") or node).child_by_field_name("name")
        if plain(name).startswith("deserialize") and generic and generic.type == "generic_name":
            self.decoded.append(
                type_expr(self.type_name(generic.named_children[1].named_children[0])) or UNKNOWN
            )
        args = self.arguments(arguments)
        if plain(name) == "getvalue" and args and self._configuration(owner_name):
            self.config(node, self.text(args[0].node), default=len(args) > 1)
        elif name:
            self.invoke(
                node,
                receiver,
                owner_name,
                name,
                args,
                awaited=parent.type == "await_expression",
                dropped=parent.type == "expression_statement",
            )
        self.visit(arguments)

    @staticmethod
    def _configuration(name: str) -> bool:
        return plain(name) in ("configuration", "config", "builderconfiguration")

    def on_element_access_expression(self, node: Node) -> None:
        owner = node.child_by_field_name("expression")
        if self._configuration(self._tail(owner)):
            args = self.arguments(node.child_by_field_name("subscript"))
            if args:
                self.config(node, self.text(args[0].node), default=False)
        self.children(node)

    def on_member_access_expression(self, node: Node) -> None:
        owner = node.child_by_field_name("expression")
        self.read(self._bare(node.child_by_field_name("name")), node, self.expr(owner))
        self.visit(owner)

    def on_assignment_expression(self, node: Node) -> None:
        if self._tail(node.child_by_field_name("left")) == "FallbackPolicy":
            self._module.traits.add("authorization")
        self.children(node)

    def on_member_binding_expression(self, node: Node) -> None:
        self.read(self._bare(node.named_children[0]), node, self.expr(self._condition(node)))

    def _create(self, node: Node, type_name: str) -> None:
        listed = node.child_by_field_name("arguments") or self.first(node, "argument_list")
        self.construct(type_name, node, self.arguments(listed))
        self.visit(listed)
        initializer = node.child_by_field_name("initializer") or self.first(
            node, "initializer_expression"
        )
        for item in initializer.named_children if initializer else []:
            left = item.child_by_field_name("left")
            if item.type == "assignment_expression" and left and left.type == "identifier":
                self.refer("read", self.code(left), item, receiver=("type", type_name), write=True)
                self.visit(item.child_by_field_name("right"))
            else:
                self.visit(item)

    def on_object_creation_expression(self, node: Node) -> None:
        if name := self.type_name(node.child_by_field_name("type")):
            self._create(node, name)

    def expr(self, node: Node | None) -> Expr:
        if node is None:
            return UNKNOWN
        kind = node.type
        if kind == "identifier":
            return self.named(self.code(node))
        if kind == "this":
            return ("self",)
        if kind == "base":
            return ("super",)
        if kind == "member_access_expression":
            owner = self.expr(node.child_by_field_name("expression"))
            name = self._bare(node.child_by_field_name("name"))
            return UNKNOWN if owner == UNKNOWN else ("member", owner, name)
        if kind == "invocation_expression":
            return self._result(node)
        if kind == "object_creation_expression":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if kind == "cast_expression":
            return type_expr(self.type_name(node.child_by_field_name("type"))) or UNKNOWN
        if kind == "as_expression":
            return type_expr(self.type_name(node.child_by_field_name("right"))) or UNKNOWN
        if kind in ("await_expression", "parenthesized_expression", "postfix_unary_expression"):
            return self.expr(node.named_children[0]) if node.named_children else UNKNOWN
        return UNKNOWN

    def _result(self, node: Node) -> Expr:
        receiver, _, name, _ = self._callee(node)
        short = plain(name)
        if short == "configureawait" and receiver:
            return receiver
        args = self.arguments(node.child_by_field_name("arguments"))
        if short in c.SERIALIZE and args:
            return self.expr(args[0].node)
        generic = (node.child_by_field_name("function") or node).child_by_field_name("name")
        if generic and generic.type == "generic_name":
            return type_expr(self.type_name(generic.named_children[1].named_children[0])) or UNKNOWN
        if receiver == UNKNOWN or not name:
            return UNKNOWN
        return ("result", receiver, name)

    def text(self, node: Node | None) -> Text | None:
        if node is None:
            return None
        if node.type in ("string_literal", "verbatim_string_literal", "raw_string_literal"):
            inner = [n for n in node.named_children if "content" in n.type or "escape" in n.type]
            if inner:
                return ("".join(self.code(item) for item in inner),)
            return (self.code(node).strip('@"'),)
        if node.type == "interpolated_string_expression":
            parts: list = []
            for child in node.named_children:
                if child.type == "interpolation":
                    values = [n for n in child.named_children if "brace" not in n.type]
                    parts.append(self.expr(values[0]) if values else UNKNOWN)
                elif "content" in child.type or "escape" in child.type:
                    parts.append(self.code(child))
            return tuple(parts) or ("",)
        if node.type == "parenthesized_expression":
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
        if node.type != "anonymous_object_creation_expression":
            return None
        found: dict[str, tuple[Node, str]] = {}
        children = node.children
        for index, child in enumerate(children):
            if not child.is_named:
                continue
            following = children[index + 1] if index + 1 < len(children) else None
            previous = children[index - 1] if index else None
            if following is not None and following.type == "=":
                found[self.code(child)] = (children[index + 2], "unknown")
            elif previous is None or previous.type != "=":
                found[self._tail(child)] = (child, "unknown")
        return found or None

    def handler_parameters(self, node: Node) -> list[tuple[str, str | None]]:
        listed = node.child_by_field_name("parameters")
        if listed is None:
            return []
        if listed.type != "parameter_list":
            return [(self.code(listed), None)]
        return [(item.name, item.type) for item in self.parameters(listed)]

    def type_name(self, node: Node | None) -> str | None:
        if node is None or node.type in ("implicit_type", "tuple_type", "pointer_type"):
            return None
        if node.type == "nullable_type":
            return self.type_name(node.child_by_field_name("type") or node.named_children[0])
        if node.type == "array_type":
            inner = self.type_name(node.child_by_field_name("type"))
            return f"{inner or 'object'}[]"
        if node.type == "generic_name":
            name = self.code(node.named_children[0])
            args = node.named_children[1].named_children if len(node.named_children) > 1 else []
            return unwrap(name, [self.type_name(item) for item in args])
        name = self.code(node)
        return None if name in ("void", "Task", "ValueTask") else name


def unwrap(name: str, args: list[str | None]) -> str | None:
    short = plain(name.rsplit(".", 1)[-1])
    if short in c.TRANSPARENT:
        return args[0] if args else None
    if short in c.BOXES and args and args[-1] and value_class(args[-1]) == "unknown":
        return f"box:{args[-1]}"
    return name

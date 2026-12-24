"""Offline grammar adapters. Parsing never imports or executes repository code."""

import hashlib
import json
import re
from pathlib import PurePosixPath

import tree_sitter_c_sharp
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from .models import Analyzer, Declaration, Kind, Reference

TYPES: dict[str, Kind] = {
    "class_declaration": "class",
    "class_definition": "class",
    "struct_declaration": "class",
    "record_declaration": "schema",
    "interface_declaration": "interface",
    "type_alias_declaration": "schema",
}
FIELDS = {
    "property_declaration",
    "property_signature",
    "public_field_definition",
    "field_definition",
}
FUNCTIONS = {
    "function_definition",
    "function_declaration",
    "method_definition",
    "method_declaration",
    "method_signature",
    "constructor_declaration",
    "local_function_statement",
}
CALLS = {"call", "call_expression", "invocation_expression"}
PUBLISH = {"publish", "publishasync", "send", "sendasync", "emit", "produce", "produceasync"}
SUBSCRIBE = {"subscribe", "subscribeasync", "consume", "consumeasync", "on", "receive", "listen"}


def digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def text(n: Node | None) -> str:
    return (n.text or b"").decode() if n else ""


def get(n: Node | None, field: str) -> Node | None:
    return n.child_by_field_name(field) if n else None


def fingerprint(n: Node | None, skip: Node | None = None) -> str:
    """Ignore comments and trivia, preserving literal values and operators."""
    if not n:
        return ""
    stack = [n]
    tokens = []
    while stack:
        part = stack.pop()
        if part == skip or part.type.endswith("comment"):
            continue
        if part.child_count:
            stack.extend(reversed(part.children))
        else:
            tokens.append(text(part))
    return digest(*tokens)


def literal(n: Node) -> str:
    if n.type in {"string_literal", "string", "template_string"} and not any(
        c.type in {"interpolation", "template_substitution"} for c in n.named_children
    ):
        return text(n)[1:-1]
    return ""


def type_name(n: Node | None) -> str:
    names = re.findall(r"[A-Za-z_$][\w$]*", text(n))
    return names[-1] if names else ""


def constructed(n: Node | None) -> str:
    if not n:
        return ""
    if n.type in {"object_creation_expression", "new_expression"}:
        return type_name(get(n, "type") or get(n, "constructor"))
    if n.type == "call":
        return type_name(get(n, "function"))
    return ""


def message(n: Node, owner: Declaration, bindings: dict[str, str]) -> None:
    fn = text(get(n, "function"))
    method, _, generic = fn.partition("<")
    name = method.rsplit(".", 1)[-1]
    line = n.start_point.row + 1
    owner.references.append(Reference("calls", name, line))
    op = name.lower().replace("_", "")
    args = get(n, "arguments")
    if op not in PUBLISH | SUBSCRIBE or not args:
        return
    values = [
        a.named_children[-1]
        if a.type in {"argument", "keyword_argument"} and a.named_children
        else a
        for a in args.named_children
        if not a.type.endswith("comment")
    ]
    topic = literal(values[0]) if values else ""
    contract = type_name(get(n, "type_arguments")) or generic.rstrip(">").split(".")[-1]
    handler = ""
    if values:
        value = values[-1]
        contract = contract or constructed(value) or bindings.get(text(value), "")
        if op in SUBSCRIBE and value.type == "identifier":
            handler = text(value)
        if not topic and values[0].type == "identifier" and text(values[0])[:1].isupper():
            contract = contract or text(values[0])
    if topic or contract:
        owner.references.append(
            Reference(
                "produces" if op in PUBLISH else "consumes",
                topic or contract,
                line,
                contract,
                handler,
            )
        )


def declaration(n: Node, owner: Declaration) -> Declaration | None:
    kind = n.type
    name = get(n, "name")
    line = n.start_point.row + 1
    in_type = owner.kind in {"class", "interface", "schema"}
    if kind in TYPES:
        return Declaration(text(name), TYPES[kind], line)
    value = get(n, "value")
    if (
        kind == "variable_declarator"
        and value
        and value.type in {"arrow_function", "function_expression"}
    ):
        n = value
    elif kind not in FUNCTIONS:
        typ = get(n, "type")
        if kind == "assignment" and typ:
            name = get(n, "left")
        elif (
            kind == "variable_declarator"
            and n.parent
            and n.parent.parent
            and n.parent.parent.type == "field_declaration"
        ):
            typ = get(n.parent, "type")
        elif (
            kind == "parameter"
            and n.parent
            and n.parent.parent
            and n.parent.parent.type == "record_declaration"
        ):
            pass
        elif kind not in FIELDS:
            return None
        if not in_type or not name:
            return None
        required = not any(c.type in {"?", "="} for c in n.children)
        required &= not text(typ).endswith("?") and "None" not in text(typ)
        return Declaration(
            text(name).strip("'\""), "property", line, fingerprint(typ), required=required
        )
    body = get(n, "body")
    return Declaration(
        text(name),
        "method" if in_type else "function",
        line,
        fingerprint(n, body),
        fingerprint(body),
    )


def inspect(n: Node, owner: Declaration, bindings: dict[str, str]) -> None:
    line = n.start_point.row + 1
    kind = n.type
    if kind in CALLS:
        message(n, owner, bindings)
    elif kind in {"assignment", "variable_declarator"} or kind.endswith("parameter"):
        name = get(n, "name") or get(n, "left") or get(n, "pattern") or n.named_child(0)
        typ = get(n, "type")
        value = get(n, "value") or get(n, "right")
        if kind == "variable_declarator" and n.parent and n.parent.type == "variable_declaration":
            typ = get(n.parent, "type")
            value = n.named_children[-1]
        contract = constructed(value) or type_name(typ)
        if name and contract:
            bindings[text(name)] = contract
            owner.references.append(Reference("references", contract, line))
            if kind.endswith("parameter") and owner.name.lower() in {
                "consume",
                "handle",
                "handleasync",
            }:
                owner.references.append(Reference("consumes", contract, line, contract))
    elif kind in {
        "attribute",
        "member_expression",
        "member_access_expression",
        "subscript",
        "subscript_expression",
    }:
        member = get(n, "attribute") or get(n, "property") or get(n, "name")
        index = get(n, "subscript") or get(n, "index")
        name = literal(index) if index else text(member)
        if name:
            receiver = text(get(n, "object") or get(n, "expression") or get(n, "value"))
            owner.references.append(Reference("references", name, line, bindings.get(receiver, "")))
    elif kind in {"object_creation_expression", "new_expression"}:
        owner.references.append(Reference("references", constructed(n), line))

    if kind in {"pair", "keyword_argument", "assignment_expression", "assignment"}:
        key = get(n, "key") or get(n, "name") or get(n, "left")
        value = get(n, "value") or get(n, "right")
        if not key or not value or owner.kind not in {"method", "function", "file"}:
            return
        if kind == "assignment" and key.type != "attribute":
            return
        field = literal(key) or text(key).rsplit(".", 1)[-1]
        mapping = Declaration(field, "mapping", line, body=fingerprint(value))
        source = get(value, "attribute") or get(value, "property") or get(value, "name")
        if source:
            mapping.references.append(Reference("maps", text(source), line))
        owner.children.append(mapping)


class SyntaxAnalyzer:
    def __init__(self, language: str, grammar: Language):
        self.language = language
        self.grammar = grammar

    def parse(self, path: str, text: str) -> Declaration | None:
        root = Parser(self.grammar).parse(text.encode()).root_node
        if root.has_error:
            return None
        file = Declaration(PurePosixPath(path).name, "file", 1)
        stack: list[tuple[Node, Declaration, dict[str, str]]] = [(root, file, {})]
        while stack:
            node, owner, bindings = stack.pop()
            item = declaration(node, owner)
            if item:
                owner.children.append(item)
                owner, bindings = item, bindings.copy()
                if node.parent and node.parent.type == "decorated_definition":
                    for deco in node.parent.named_children:
                        if deco.type == "decorator":
                            stack.append((deco, owner, bindings))
            inspect(node, owner, bindings)
            stack.extend(
                (child, owner, bindings)
                for child in reversed(node.named_children)
                if not (node.type == "decorated_definition" and child.type == "decorator")
            )
        if not file.children or file.references:
            file.body = fingerprint(root)
        return file


class JsonSchemaAnalyzer:
    language = "json-schema"

    def parse(self, path: str, text: str) -> Declaration | None:
        file = Declaration(PurePosixPath(path).name, "file", 1)
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return file
        name = data.get("title") or PurePosixPath(path).stem.removesuffix(".schema")
        props = data.get("properties")
        if not isinstance(name, str) or not isinstance(props, dict):
            return file
        schema = Declaration(name, "schema", 1)
        file.children.append(schema)
        required = data.get("required", [])
        for key, prop in props.items():
            if isinstance(prop, dict):
                signature = digest(json.dumps(prop.get("type", prop.get("$ref")), sort_keys=True))
                line = text[: text.find(json.dumps(key) + ":")].count("\n") + 1
                schema.children.append(
                    Declaration(
                        key,
                        "property",
                        line,
                        signature,
                        required=isinstance(required, list) and key in required,
                    )
                )
        return file


js = SyntaxAnalyzer("javascript", Language(tree_sitter_javascript.language()))
ANALYZERS: dict[str, Analyzer] = {
    ".cs": SyntaxAnalyzer("csharp", Language(tree_sitter_c_sharp.language())),
    ".ts": SyntaxAnalyzer("typescript", Language(tree_sitter_typescript.language_typescript())),
    ".tsx": SyntaxAnalyzer("typescript", Language(tree_sitter_typescript.language_tsx())),
    ".js": js,
    ".jsx": js,
    ".py": SyntaxAnalyzer("python", Language(tree_sitter_python.language())),
    ".json": JsonSchemaAnalyzer(),
}

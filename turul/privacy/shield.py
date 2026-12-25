"""The only way to a model or a coding agent: through the tokenizer.

A ``Shield`` belongs to one conversation. It clears text piece by piece and builds the
payload from cleared pieces, so that nothing else can get into one by accident.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ..errors import PrivacyViolation
from .tokenizer import Person, Style, Tokenizer

_KEY = object()
_FIELD = re.compile(r"[a-z][a-z_]{0,39}")
_ALIAS = re.compile(r"[a-z][1-9]\d{0,5}")
TOKEN = re.compile(r"<([a-z_]+):([1-9]\d*)>")
# Replacing one value can uncover another. More rounds than this mean something is wrong.
ROUNDS = 4


class _Sealed:
    __slots__ = ("replaced", "text")
    text: str
    replaced: int

    def __init__(self, key: object, text: str, replaced: int):
        if key is not _KEY:
            raise PrivacyViolation("a text for a model was not produced by the privacy boundary")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "replaced", replaced)

    def __setattr__(self, name: str, value: object) -> None:
        raise PrivacyViolation("a text that was cleared for a model cannot be changed")


class Cleared(_Sealed):
    """A piece of text without the personal data and secrets that Turul recognizes."""

    def cut(self, length: int) -> Cleared:
        """The start of the text. A token is never cut in half."""
        if len(self.text) <= length:
            return self
        text = self.text[:length]
        return Cleared(_KEY, re.sub(r"<[a-z_]*(?::\d*)?\Z", "", text), self.replaced)

    def lines(self, first: int, last: int) -> Cleared:
        """Some of the lines, counted from 1."""
        return Cleared(_KEY, "\n".join(self.text.split("\n")[first - 1 : last]), self.replaced)


class Payload(_Sealed):
    """Everything one request says to a model."""


class Shield:
    def __init__(self, people: Iterable[Person] = (), names: Iterable[str] = ()):
        """``names`` are the operator's own words, such as the names of providers."""
        self._names = frozenset(names)
        parts = {part for name in self._names for part in re.split(r"[^\w]+", name) if part}
        self._tokenizer = Tokenizer(people, keep=self._names | parts)

    def learn(self, people: Iterable[Person]) -> None:
        for person in people:
            self._tokenizer.learn(person)

    @property
    def known(self) -> int:
        """Grows with every name that is found. What was cleared before may have it as well."""
        return self._tokenizer.known

    def stale(self, cleared: Cleared, since: int) -> bool:
        """Whether something that was learned after ``known`` was ``since`` is still in it."""
        return self._tokenizer.mentions(cleared.text, since)

    def marks(self, key: bytes, texts: Iterable[str]) -> dict[str, list[str]]:
        """Fingerprints of what the tokens in cleared texts stand for.

        They say nothing without the key. Many people are called Anna, so a full name counts
        alone where there is one.
        """
        wanted = {match[0] for text in texts for match in TOKEN.finditer(text)}
        forms: dict[str, list[str]] = {}
        for token, form in self._tokenizer.forms():
            if token in wanted:
                forms.setdefault(token, []).append(form)
        return {
            token: [
                _mark(key, token, form) for form in [form for form in found if " " in form] or found
            ]
            for token, found in forms.items()
        }

    def same(self, keys: Sequence[bytes], marks: Mapping[str, list[str]]) -> dict[str, str]:
        """The tokens of another conversation, with those of this one for the same values."""
        kinds = {token.partition(":")[0] for token in marks}
        known = {
            _mark(key, token, form): token
            for token, form in self._tokenizer.forms()
            if token.partition(":")[0] in kinds
            for key in keys
        }
        found = {}
        for token, own in marks.items():
            if now := next((known[mark] for mark in own if mark in known), None):
                found[token] = now
        return found

    def resolve(self, text: str) -> str:
        """A text of a model with what its tokens stand for.

        Only for finding things in the system where they are, with the access of the person
        who asked. It must not be stored, logged or shown to a model.
        """
        return TOKEN.sub(lambda match: self._tokenizer.original(match[0]) or match[0], text)

    def translate(self, text: str, tokens: Mapping[str, str]) -> Cleared:
        """A text that another conversation cleared, with the tokens of this one.

        ``tokens`` has the new token of every old one that is known. The others get tokens
        that nothing else has.
        """
        tokens = dict(tokens)

        def swap(match: re.Match[str]) -> str:
            if match[0] not in tokens:
                tokens[match[0]] = self._tokenizer.reserve(match[1])
            return tokens[match[0]]

        return self.clear(TOKEN.sub(swap, text))

    def original(self, token: str) -> str | None:
        """What a token stands for, only for the person who may see where it came from."""
        return self._tokenizer.original(token)

    def clear(self, text: str, style: Style = "text") -> Cleared:
        return self._clear(lambda: self._tokenizer(text, style), style)

    def field(self, name: str, value: Any) -> Cleared:
        """The value of a named field, for example of a log record."""
        if value is None or isinstance(value, bool):
            return Cleared(_KEY, json.dumps(value), 0)
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        return self._clear(lambda: self._tokenizer.field(name, text), "text")

    def _clear(self, first: Callable[[], tuple[str, int]], style: Style) -> Cleared:
        try:
            text, total = first()
            for _ in range(ROUNDS):
                text, more = self._tokenizer(text, style)
                if not more:
                    return Cleared(_KEY, text, total)
                total += more
        except Exception:
            # The original error could quote the text.
            raise PrivacyViolation("a text could not be checked for personal data") from None
        raise PrivacyViolation("a text could not be cleared of personal data")

    def seal(self, content: Mapping[str, Any], words: frozenset[str] = frozenset()) -> Payload:
        """Put cleared pieces together. ``words`` are the fixed words of the caller."""
        replaced = 0

        def visit(value: Any) -> Any:
            nonlocal replaced
            if type(value) is Cleared:
                replaced += value.replaced
                return value.text
            if value is None or isinstance(value, bool | int | float):
                return value
            if isinstance(value, Mapping):
                if not all(isinstance(key, str) and _FIELD.fullmatch(key) for key in value):
                    raise PrivacyViolation("a payload has a field that is not fixed")
                return {key: visit(item) for key, item in value.items()}
            if isinstance(value, list | tuple):
                return [visit(item) for item in value]
            if isinstance(value, str) and (
                value in words or value in self._names or _ALIAS.fullmatch(value)
            ):
                return value
            raise PrivacyViolation("a payload has a text that was not cleared")

        text = json.dumps(visit(content), ensure_ascii=False, separators=(",", ":"))
        return Payload(_KEY, text, replaced)


def _mark(key: bytes, token: str, form: str) -> str:
    kind = token.partition(":")[0]
    return hmac.new(key, f"{kind}\0{form}".encode(), hashlib.sha256).hexdigest()[:32]

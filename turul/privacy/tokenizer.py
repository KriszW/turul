"""The PII tokenizer: replaces personal data and secrets in text with tokens.

It works in layers, from what is certain to what is likely: secrets, people that Turul
knows, identifiers with a recognizable form, fields whose name says what they hold, and
names in prose. Detection is best effort. A name that no layer knows gets through, which
is why ``tests/test_people.py`` states what is found and what is missed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from typing import Literal, NamedTuple

from . import patterns
from .names import AMBIGUOUS, GIVEN, NOBODY, ORDINARY, fold
from .patterns import GROUP, ROLE, Detector, field_kind

# Code has names such as ``token = read()`` that are not data, so it is treated with care.
Style = Literal["text", "code"]

_WORD = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")
_BETWEEN = re.compile(r"[ \u00a0]|[ \u00a0][A-Z]\.[ \u00a0]")
_CAMEL = re.compile(r"(?<!Mc)(?<!Mac)(?<!['\u2019-])\B[A-Z]")
_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
# What directories add to a name: 'Kovács, Dóra (Legal)'.
_SUFFIX = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")

# Matches of these can go on after the name, or not be a name at all.
_LOOSE = (
    patterns.LABEL,
    patterns.TITLE,
    patterns.GREETING,
    patterns.CUE,
    patterns.SPEAKER,
)
_FULL = (patterns.CUE, patterns.SPEAKER)


class _Flat(dict[int, str]):
    """Letters without accents. Every one stays one, so that places in a text stay the same."""

    def __missing__(self, code: int) -> str:
        char = chr(code)
        plain = fold(char)
        self[code] = plain if len(plain) == 1 else char
        return self[code]


_FLAT = _Flat()


class Person(NamedTuple):
    """Somebody a provider told us about, with every other name they go by."""

    name: str
    aliases: tuple[str, ...] = ()


class Tokenizer:
    """Replaces sensitive values with tokens, giving equal values equal tokens.

    ``<email:1>`` stays ``<email:1>`` for the lifetime of the tokenizer, so a reader
    can still see that two lines concern the same person. Secrets all become
    ``<secret>``. Values are kept in memory only, and no secret is kept at all.

    ``keep`` has the names of systems: a service account called 'payments' must not hide
    every 'payments' in the text.
    """

    def __init__(self, people: Iterable[Person] = (), keep: Iterable[str] = ()) -> None:
        self._keep = ORDINARY | NOBODY | {fold(word) for word in keep}
        self._numbers: dict[str, dict[str, int]] = {}
        self._people_with: dict[str, set[int]] = {}
        # Spellings that are replaced wherever they appear, and their tokens.
        self._learned: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None
        self._recent: tuple[int, int, re.Pattern[str]] | None = None
        # What was written where a token stands now.
        self._values: dict[str, str] = {}
        self._count = 0
        for person in people:
            self.learn(person)

    def learn(self, person: Person) -> None:
        """Replace this person from now on, under every name they go by.

        Some senders have no name, or are not a person. Learning the words of
        'Shop Support' would hide every 'support' in the text.
        """
        shared = False
        name = _SUFFIX.sub("", person.name)
        addresses = [part for part in (name, *person.aliases) if "@" in part]
        boxes = [address.partition("@")[0] for address in addresses]
        if "@" in name:
            # 'klara.toth@shop.example' says how she is called, 'help.desk@' does not.
            words = re.split(r"[._]", boxes[0])
            name = " ".join(words) if len(words) > 1 and _given(words) else name
        elif not _given(words := _WORD.findall(name)):
            shared = any(map(_is_role, boxes))
            if _is_role(name) or (shared and len(words) < 2):
                return
        token = self._person(name)
        if shared:
            # Either the name of a company or a person with a rare name: only as a whole.
            self._remember(name, token)
        else:
            self._spell(name, token)
        # The first part of somebody's own address is often how they sign in.
        parts = [fold(word) for word in _WORD.findall(name) if len(word) > 2]
        logins = [
            box
            for box in boxes
            if not (shared or _is_role(box))
            and (re.search(r"[\d._-]", box) or any(part in fold(box) for part in parts))
        ]
        for alias in (person.name, *person.aliases, *logins):
            self._remember(alias, token)

    def __call__(self, text: str, style: Style = "text") -> tuple[str, int]:
        """The transformed text and how many values were replaced."""
        self._count = 0
        text = _readable(text)
        for detector in patterns.CODE_SECRETS if style == "code" else patterns.TEXT_SECRETS:
            text = self._detect(detector, text)
        text = self._recall(text)
        for detector in patterns.IDENTIFIERS:
            text = self._detect(detector, text)
        text = self._find(patterns.HOME, text, "account")
        text = self._find(patterns.MARK, text, "account")
        if style == "text":
            text = self._find(patterns.LABELLED_LINE, text, _line_kind)
            for pattern in (
                patterns.JSON,
                patterns.ESCAPED_JSON,
                patterns.PAIR,
                patterns.LABEL,
            ):
                text = self._find(pattern, text, field_kind)
            text = self._find(patterns.PATH_ID, text, "id")
            text = self._find(patterns.USER, text, "account")
            for pattern in (
                patterns.MENTION,
                patterns.TITLE,
                patterns.GREETING,
                patterns.CUE,
                patterns.SPEAKER,
            ):
                text = self._find(pattern, text, "person")
        text = self._prose(text, style)
        # What a field revealed can also stand elsewhere, even before it.
        return self._recall(text), self._count

    @property
    def known(self) -> int:
        """How many spellings are replaced everywhere. It grows with every name that is found."""
        return len(self._learned)

    def mentions(self, text: str, since: int) -> bool:
        """Whether a text has a spelling that was learned after ``known`` was ``since``."""
        if since >= self.known:
            return False
        if self._recent is None or self._recent[:2] != (since, self.known):
            fresh = [*self._learned][since:]
            self._recent = (since, self.known, _spellings(fresh))
        return bool(self._recent[2].search(_flat(text)))

    def forms(self) -> Iterator[tuple[str, str]]:
        """Every token with each way in which its value was written. Secrets are not kept."""
        for kind, numbers in self._numbers.items():
            for form, number in numbers.items():
                if not form.startswith("<"):
                    yield f"<{kind}:{number}>", form

    def original(self, token: str) -> str | None:
        """What a token stands for, unless that is a secret."""
        return self._values.get(token)

    def reserve(self, kind: str) -> str:
        """A token of this kind that stands for something unknown."""
        numbers = self._numbers.setdefault(kind, {})
        number = max(numbers.values(), default=0) + 1
        numbers[f"<{kind}:{number}>"] = number
        return f"<{kind}:{number}>"

    def field(self, name: str, value: str) -> tuple[str, int]:
        """The value of a named field, for example a column of a query result."""
        self._count = 0
        kind = field_kind(name)
        if kind and "<" not in value and self._holds(kind, value):
            return self._replace(kind, value), 1
        return self(value)

    # --- layers -----------------------------------------------------------------------

    def _detect(self, detector: Detector, text: str) -> str:
        group = "value" if "value" in detector.pattern.groupindex else 0

        def swap(match: re.Match[str]) -> str:
            value = match.group(group)
            if value.startswith("<") or not detector.accept(value):
                return match.group()
            self._count += 1
            # A key can span lines. Those after it keep their numbers.
            token = self._token(detector.kind, value) + "\n" * value.count("\n")
            return _within(match, group, token)

        return detector.pattern.sub(swap, text)

    def _find(
        self, pattern: re.Pattern[str], text: str, kind: str | Callable[[str], str | None]
    ) -> str:
        groups = [name for name in ("value", "other", "bare") if name in pattern.groupindex]

        def swap(match: re.Match[str]) -> str:
            found = kind if isinstance(kind, str) else kind(match["key"])
            group = next((name for name in groups if match[name] is not None), None)
            if not found or not group:
                return match.group()
            value = match[group]
            if pattern in _LOOSE and found in ("person", "account"):
                value = self._leading(value)
                if pattern in _FULL and " " not in value:
                    return match.group()
            if "<" in value or not self._holds(found, value):
                return match.group()
            # 'customerId: string' describes a field and has no value.
            if pattern is patterns.LABEL and found == "id" and not re.search(r"\d", value):
                return match.group()
            return _within(match, group, self._replace(found, value), len(value))

        return pattern.sub(swap, text)

    def _prose(self, text: str, style: Style) -> str:
        """Given names with the capitalized words that belong to them."""
        words = list(_WORD.finditer(text))
        spans: list[tuple[int, int]] = []

        def joined(left: int) -> bool:
            return bool(_BETWEEN.fullmatch(text, words[left].end(), words[left + 1].start()))

        at = 0
        while at < len(words):
            word = words[at].group()
            plain = fold(word)
            # 'Anna-Maria' counts if its first part does.
            given = plain not in self._keep and plain.split("-")[0] in GIVEN
            if not word[0].isupper() or not (given or (plain in AMBIGUOUS and not word.isupper())):
                at += 1
                continue
            first = last = at
            while (
                last + 1 < len(words)
                and last - at < 3
                and joined(last)
                and self._is_name(words[last + 1].group())
            ):
                last += 1
            # Hungarian and some other names put the family first.
            if given and last == at and first and joined(first - 1):
                first -= self._is_name(words[first - 1].group())
            if last > first or (given and style == "text"):
                spans.append((words[first].start(), words[last].end()))
            at = last + 1
        # Full names first, so that a given name alone gets the token of that person.
        for start, end in spans:
            if " " in text[start:end]:
                self._person(text[start:end])
        parts, done = [], 0
        for start, end in spans:
            parts += [text[done:start], self._replace("person", text[start:end])]
            done = end
        return "".join([*parts, text[done:]])

    def _holds(self, kind: str, value: str) -> bool:
        """Whether a value of this kind says anything about a person."""
        plain = fold(value.strip())
        if not plain or plain in NOBODY:
            return False
        if kind == "account":
            return plain not in self._keep and not GROUP.search(value)
        return kind != "person" or not GROUP.search(value)

    def _is_name(self, word: str) -> bool:
        """Whether a word can be part of a name: 'Kovács' or 'KOVACS', not 'OrderService'."""
        if len(word) < 2 or not word[0].isupper() or fold(word) in self._keep:
            return False
        return word.isupper() or not _CAMEL.search(word)

    def _leading(self, value: str) -> str:
        """The words at the start that can be a name: one of 'anna logged in'."""
        words = value.split(" ")
        if fold(words[0].strip(".,")) in self._keep:
            return ""
        count = 1
        while count < len(words) and self._is_name(words[count]):
            count += 1
        # 'Payments Team' stays whole, so that it is recognized as a group.
        if count < len(words) and GROUP.search(words[count]):
            count += 1
        return " ".join(words[:count]).rstrip(".")

    # --- tokens -----------------------------------------------------------------------

    def _recall(self, text: str) -> str:
        if not self._learned:
            return text
        if self._pattern is None:
            self._pattern = _spellings(self._learned)
        # A name can be written without the accents it was learned with, and the other way.
        flat = _flat(text)
        # A name in an address of somebody is a part of it, and the address has its own token.
        whole = {at: match.span() for match in _addresses(flat) for at in range(*match.span())}
        parts, done = [], 0
        for match in self._pattern.finditer(flat):
            if whole.get(match.start(), match.span()) != match.span():
                continue
            parts += [text[done : match.start()], self._learned.get(match[0].lower(), "<person>")]
            done = match.end()
        self._count += len(parts) // 2
        return "".join([*parts, text[done:]])

    def _replace(self, kind: str, value: str) -> str:
        self._count += 1
        plain = value.strip()
        if kind in ("person", "account"):
            token = self._person(plain)
            self._spell(plain, token)
            return token
        token = self._token(kind, plain)
        # Plain numbers would match things that have nothing to do with them.
        if kind in ("address", "id") and re.search(r"\d", plain) and re.search(r"[^\W\d]", plain):
            self._remember(plain, token)
        return token

    def _spell(self, name: str, token: str) -> None:
        """Remember the ways a name is written."""
        self._remember(name, token)
        words = _WORD.findall(name)
        if len(words) < 2 or re.search(r"[\d@]", name):
            return
        self._remember(" ".join(words), token)
        self._remember(" ".join(reversed(words)), token)
        self._remember(f"{words[-1]}, {' '.join(words[:-1])}", token)
        # The accounts that such a person usually has.
        for account in (".".join(words), "_".join(words), words[0][0] + words[-1]):
            if len(account) > 4:
                self._remember(account, token)
        for word in words:
            if len(word) > 3 and fold(word) not in AMBIGUOUS:
                self._remember(word, token)

    def _remember(self, spelling: str, token: str) -> None:
        plain = spelling.strip()
        if len(plain) < 3 or plain.isdigit() or "<" in plain or fold(plain) in self._keep:
            return
        for form in (plain.lower(), fold(plain)):
            if form not in self._learned:
                self._learned[form] = token
                self._pattern = None

    def _person(self, name: str) -> str:
        """One token for a full name and for its parts, while only one person has them."""
        numbers = self._numbers.setdefault("person", {})
        # 'Anna Kovács', 'KOVACS, ANNA' and 'anna.kovacs' are one person, 'user1' and 'user2' two.
        words = [] if re.search(r"[\d@]", name) else sorted(map(fold, _WORD.findall(name)))
        key = " ".join(words) or fold(name)
        if key not in numbers:
            owners = [self._people_with.get(word, set()) for word in words]
            same = set.intersection(*owners) if owners else set()
            numbers[key] = same.pop() if len(same) == 1 else max(numbers.values(), default=0) + 1
            for word in words:
                self._people_with.setdefault(word, set()).add(numbers[key])
        token = f"<person:{numbers[key]}>"
        # 'Dóra Kovács' says more than 'Dóra' or 'dora.kovacs'.
        if token not in self._values or name.count(" ") > self._values[token].count(" "):
            self._values[token] = name
        return token

    def _token(self, kind: str, value: str) -> str:
        if kind == "secret":
            return "<secret>"
        numbers = self._numbers.setdefault(kind, {})
        if kind == "email":
            plain = value.lower().replace("%40", "@")
        else:
            plain = re.sub(r"[\s().-]", "", value).lower()
        token = f"<{kind}:{numbers.setdefault(plain, len(numbers) + 1)}>"
        self._values.setdefault(token, value)
        return token


def _flat(text: str) -> str:
    return text if text.isascii() else text.translate(_FLAT)


def _addresses(text: str) -> Iterator[re.Match[str]]:
    return patterns.EMAIL.finditer(text) if "@" in text or "%40" in text else iter(())


def _spellings(names: Iterable[str]) -> re.Pattern[str]:
    longest = sorted(names, key=len, reverse=True)
    return re.compile(r"(?<![\w<])(?:" + "|".join(map(re.escape, longest)) + r")(?![\w>])", re.I)


def _given(words: Iterable[str]) -> bool:
    return any(fold(word).split("-")[0] in GIVEN | AMBIGUOUS for word in words)


def _is_role(name: str) -> bool:
    return bool(GROUP.search(name) or ROLE.search(name))


def _line_kind(name: str) -> str | None:
    kind = field_kind(name)
    return kind if kind in patterns.LINE_KINDS else None


def _within(match: re.Match[str], group: str | int, token: str, length: int | None = None) -> str:
    """The whole match with one group, or the start of it, replaced."""
    start = match.start(group) - match.start()
    end = match.end(group) - match.start() if length is None else start + length
    whole = match.group()
    return whole[:start] + token + whole[end:]


def _readable(text: str) -> str:
    """Without what hides letters: escapes in JSON logs, invisible characters, loose accents."""

    def letter(match: re.Match[str]) -> str:
        char = chr(int(match[1], 16))
        return char if char.isalpha() or char == "@" else match.group()

    if "\\u" in text:
        text = _ESCAPE.sub(letter, text)
    return text if text.isascii() else unicodedata.normalize("NFC", _INVISIBLE.sub("", text))


def contains_sensitive(text: str) -> bool:
    return Tokenizer()(text)[1] > 0

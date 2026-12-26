"""Cuts files into passages that can be found, cited and shown on their own."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

LINES = 60
CHARACTERS = 6_000
# Where a passage may end once it is this long.
ENOUGH = 25
LONGEST_WORD = 80
# PostgreSQL does not keep positions beyond this one.
LAST_POSITION = 16_383
# A search vector has a size limit, which one enormous line could reach.
SEARCHED = 50_000

_PROSE = (".md", ".markdown", ".mdx", ".rst", ".adoc", ".txt")
_HEADING = re.compile(r"(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"\s*(```|~~~)")
_WORD = re.compile(r"\w+")
# The key of a ticket, such as SHOP-12.
KEY = re.compile(r"\b[A-Z][A-Z0-9_]{1,20}-\d{1,9}\b")
_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")

# Words that say nothing about what a question is after.
COMMON = frozenset(
    "a an and are as at be been but by can could did do does for from had has have how i if in "
    "into is it its me my no not of on or our please should show so tell than that the their "
    "them then there these they this to us was we were what when where which who whom whose why "
    "will with would you your".split()
)


@dataclass(frozen=True, slots=True)
class Passage:
    first: int
    last: int
    title: str
    text: str


def plain(text: str) -> str:
    """The same text without accents."""
    if text.isascii():
        return text
    found = unicodedata.normalize("NFKD", text)
    return "".join(char for char in found if not unicodedata.combining(char))


def words(text: str) -> Iterator[str]:
    """Every word, and the parts of names such as ``OrderPlaced`` or ``order_id``."""
    for match in _WORD.finditer(plain(text)):
        whole = match.group()
        name = whole.casefold().strip("_")
        if name and len(name) <= LONGEST_WORD:
            yield name
        parts = [part for piece in whole.split("_") for part in _PART.findall(piece)]
        if len(parts) > 1:
            yield from (part.casefold() for part in parts if len(part) <= LONGEST_WORD)


def vector(path: str, title: str, text: str) -> str:
    """A PostgreSQL text search vector. It does not depend on the server's language."""
    found: dict[str, list[str]] = {}
    position = 0
    for weight, part in (("B", path), ("A", title), ("", text[:SEARCHED])):
        for word in words(part):
            position = min(position + 1, LAST_POSITION)
            places = found.setdefault(word, [])
            if len(places) < 50:
                places.append(f"{position}{weight}")
    return " ".join(f"'{word}':{','.join(places)}" for word, places in found.items())


def keywords(question: str, most: int = 16) -> list[str]:
    """The beginnings of the words to look for, so that a plural also finds the singular."""
    counted = Counter(word for word in words(question) if word not in COMMON and len(word) > 1)
    return [*dict.fromkeys(_stem(word) for word, _ in counted.most_common())][:most]


def spoken(question: str) -> dict[str, tuple[str, ...]]:
    """The whole words behind each keyword, for systems that do not know beginnings or accents."""
    found: dict[str, dict[str, None]] = {}
    for match in _WORD.finditer(unicodedata.normalize("NFC", question)):
        whole = match.group().lower().strip("_")
        for word in words(match.group()):
            if word not in COMMON and len(word) > 1:
                said = whole if plain(whole).casefold() == word else word
                found.setdefault(_stem(word), {})[said] = None
    return {word: tuple(said) for word, said in found.items()}


def terms(question: str) -> list[str]:
    """The same words for a PostgreSQL text search. A key is only found as a whole."""
    keys = [
        " <-> ".join(f"'{word}'" for word in words(key))
        for key in dict.fromkeys(KEY.findall(question))
    ]
    found = keywords(KEY.sub(" ", question))
    return [*keys, *(f"'{word}':*" if len(word) > 2 else f"'{word}'" for word in found)][:16]


def is_prose(path: str) -> bool:
    return path.lower().endswith(_PROSE)


def _stem(word: str) -> str:
    if word.isascii() and word.isalpha():
        for ending, least in (("ations", 5), ("ation", 5), ("ings", 4), ("ing", 4), ("ies", 4)):
            if word.endswith(ending) and len(word) - len(ending) >= least:
                return _single(word[: -len(ending)])
        for ending in ("es", "ed", "s", "e"):
            if word.endswith(ending) and len(word) - len(ending) >= 4:
                return _single(word[: -len(ending)])
    return word


def _single(word: str) -> str:
    """Without a doubled last consonant, so that "cancelled" and "running" find "cancel" and "run".

    Short words such as "bill" and "pass" are written that way themselves.
    """
    doubled = word[-1] == word[-2] and (len(word) > 4 or word[-1] not in "flsz")
    return word[:-1] if doubled else word


def split(path: str, text: str) -> list[Passage]:
    lines = text.removesuffix("\n").split("\n")
    found: list[Passage] = []
    for first, last, title in _sections(lines) if is_prose(path) else [(0, len(lines), "")]:
        for start, end in _cut(lines, first, last):
            body = "\n".join(lines[start:end])
            if body.strip():
                found.append(Passage(start + 1, end, title, body))
    return found


def _sections(lines: list[str]) -> Iterator[tuple[int, int, str]]:
    """Parts of a document, each with the headings above it."""
    above: list[tuple[int, str]] = []
    start, title, fenced = 0, "", False
    for number, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
        if fenced or not (match := _HEADING.match(line)):
            continue
        if number > start:
            yield start, number, title
        level = len(match[1])
        above = [item for item in above if item[0] < level] + [(level, match[2])]
        start, title = number, " > ".join(name for _, name in above)[:300]
    yield start, len(lines), title


def _cut(lines: list[str], first: int, last: int) -> Iterator[tuple[int, int]]:
    """Cut a long part, if possible at an empty line in front of the least indented text."""
    start = first
    while start < last:
        end, size = start, 0
        while end < last and end - start < LINES:
            size += len(lines[end]) + 1
            if size > CHARACTERS and end > start:
                break
            end += 1
        if end < last:
            places = [
                (_indent(lines[place]), -place)
                for place in range(start + ENOUGH, end + 1)
                if lines[place].strip() and not lines[place - 1].strip()
            ]
            if places:
                end = -min(places)[1]
        yield start, end
        start = end


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())

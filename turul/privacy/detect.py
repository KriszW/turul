"""Deterministic detection of personal data and secrets in text.

This is defence in depth, not the boundary. It redacts logs and documents before a
person sees them and double-checks outbound payloads. It cannot recognize every
name or address, so passing it never makes free text acceptable for a model.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from typing import NamedTuple


def _luhn(text: str) -> bool:
    digits = [int(char) for char in text if char.isdigit()]
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = sum(digits[-1::-2]) + sum(sum(divmod(2 * d, 10)) for d in digits[-2::-2])
    return total % 10 == 0


def _iban(text: str) -> bool:
    value = text.replace(" ", "")
    if not 15 <= len(value) <= 34:
        return False
    moved = value[4:] + value[:4]
    return int("".join(str(int(char, 36)) for char in moved)) % 97 == 1


def _address(text: str) -> bool:
    try:
        found = ipaddress.ip_address(text)
    except ValueError:
        return False
    return not (found.is_loopback or found.is_unspecified)


def _phone(text: str) -> bool:
    return 9 <= sum(char.isdigit() for char in text) <= 15


class Detector(NamedTuple):
    kind: str
    pattern: re.Pattern[str]
    accept: Callable[[str], bool] = lambda text: True


CREDENTIAL_WORDS = (
    r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|account[_-]?key"
    r"|client[_-]?secret|private[_-]?key|credential|authorization|sharedaccesskey|sig)"
)
# Order matters: a secret that contains something else is removed as a whole.
DETECTORS = (
    Detector(
        "secret",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
        ),
    ),
    Detector("secret", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")),
    Detector(
        "secret",
        re.compile(
            r"\b(?:gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|xox[abeoprs]-[\w-]{10,}"
            r"|sk-[\w-]{16,}|sk_(?:live|test)_\w{10,}|AIza[\w-]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16})"
        ),
    ),
    Detector("secret", re.compile(r"(?i)(?<=\bbearer )[\w.~+/-]{8,}=*|(?<=\bbasic )[\w+/]{8,}=*")),
    Detector("secret", re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)")),
    Detector(
        "secret",
        re.compile(
            rf"(?i)(?<![a-z])(?:[\w-]*{CREDENTIAL_WORDS}[\"']?\s*[=:]\s*)"
            r"(?P<value>\"[^\"\n]+\"|'[^'\n]+'|[^\s,;&\"'<]{4,})"
        ),
    ),
    Detector("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    Detector(
        "iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"), _iban
    ),
    Detector("card", re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), _luhn),
    Detector("national_id", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    Detector("ip", re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\w)"), _address),
    Detector(
        "ip", re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{0,4}:){3,7}[0-9a-fA-F]{0,4}(?![\w:])"), _address
    ),
    Detector(
        "phone",
        re.compile(
            r"(?<![\w+.])(?:\+\d{1,3}[ .-]?|\(\d{2,4}\)[ .-]?|0\d{1,3}[ -])\d[\d ().-]{5,}\d\b"
        ),
        _phone,
    ),
)


class Tokenizer:
    """Replaces sensitive values with tokens, giving equal values equal tokens.

    ``<email:1>`` stays ``<email:1>`` for the lifetime of the tokenizer, so a reader
    can still see that two lines concern the same person. Secrets all become
    ``<secret>``. Values are kept in memory only and there is no reverse lookup.
    """

    def __init__(self) -> None:
        self._known: dict[str, dict[str, int]] = {}

    def __call__(self, text: str) -> tuple[str, int]:
        """The transformed text and how many values were replaced."""
        count = 0
        for detector in DETECTORS:

            def swap(match: re.Match[str], detector: Detector = detector) -> str:
                nonlocal count
                group = "value" if "value" in detector.pattern.groupindex else 0
                value = match.group(group)
                if value.startswith("<") or not detector.accept(value):
                    return match.group()
                count += 1
                start = match.start(group) - match.start()
                end = match.end(group) - match.start()
                return (
                    match.group()[:start]
                    + self._token(detector.kind, value)
                    + (match.group()[end:])
                )

            text = detector.pattern.sub(swap, text)
        return text, count

    def _token(self, kind: str, value: str) -> str:
        if kind == "secret":
            return "<secret>"
        known = self._known.setdefault(kind, {})
        plain = re.sub(r"[\s().-]", "", value).lower() if kind != "email" else value.lower()
        return f"<{kind}:{known.setdefault(plain, len(known) + 1)}>"


def contains_sensitive(text: str) -> bool:
    return Tokenizer()(text)[1] > 0

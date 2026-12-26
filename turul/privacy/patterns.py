"""What personal data and secrets look like."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from typing import NamedTuple

# --- values with a recognizable form --------------------------------------------------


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


CREDENTIAL = (
    r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|account[_-]?key"
    r"|client[_-]?secret|private[_-]?key|credential|authorization|sharedaccesskey|sig)"
)
# Order matters: a secret that contains something else is removed as a whole.
FORMED_SECRETS = tuple(
    Detector("secret", pattern)
    for pattern in (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
        ),
        re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),
        re.compile(
            r"\b(?:gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|xox[abeoprs]-[\w-]{10,}"
            r"|sk-[\w-]{16,}|sk_(?:live|test)_\w{10,}|AIza[\w-]{30,}|(?:AKIA|ASIA)[A-Z0-9]{16})"
        ),
        re.compile(r"(?i)(?<=\bbearer )[\w.~+/-]{8,}=*|(?<=\bbasic )[\w+/]{8,}=*"),
        re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),
    )
)
TEXT_SECRETS = (
    *FORMED_SECRETS,
    Detector(
        "secret",
        re.compile(
            rf"(?i)(?<![a-z])(?:[\w-]*{CREDENTIAL}[\"']?\s*[=:]\s*)"
            r"(?P<value>\"[^\"\n]+\"|'[^'\n]+'|[^\s,;&\"'<]{4,})"
        ),
    ),
)
# In code only a literal can be a secret. Anything else is a name or an expression.
CODE_SECRETS = (
    Detector(
        "secret",
        re.compile(
            rf"(?i)(?<![a-z])(?:[\w-]*{CREDENTIAL}[\"']?\s*(?:=>|:=|[=:])\s*[$@rbf]{{0,2}})"
            r"(?P<value>\"[^\"\n]{4,}\"|'[^'\n]{4,}')"
        ),
    ),
    # Password=x; inside a connection string that is itself a literal.
    Detector(
        "secret",
        re.compile(
            rf"(?i)(?<=[\"';?&])[ ]?[\w-]*{CREDENTIAL}="
            r"(?P<value>[^\s;&\"'(){}<]{4,})(?=[;&\"'])"
        ),
    ),
    *FORMED_SECRETS,
)
EMAIL = re.compile(r"[\w.+-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+")
IDENTIFIERS = (
    Detector("email", EMAIL),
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
    Detector(
        "mac",
        re.compile(
            r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}(?![\w:-])"
        ),
    ),
)

# --- fields ---------------------------------------------------------------------------
#
# The patterns below have the name of the field in ``key`` and its content in the first of
# ``value``, ``other`` and ``bare`` that matched.

WHO = frozenset(
    "assignee author caller contact customer driver employee guest holder member owner passenger"
    " patient payer person recipient reporter requester sender subscriber user visitor".split()
)
NAME_PARTS = frozenset("display family first full given last maiden middle nick sur".split())
# Fields that hold the account of a person, but just as often the one of a service.
ACCOUNTS = frozenset(
    "actor author caller createdby login modifiedby owner requestedby requester sender subscriber"
    " updatedby upn user username".split()
)
KINDS = {
    "person": frozenset("nickname surname firstname lastname fullname displayname".split()),
    "id": frozenset("oid puid sub msisdn".split()),
    "birth": frozenset("birthdate birthday dateofbirth dob".split()),
    "phone": frozenset("cell mobile phone telephone".split()),
    "address": frozenset("postalcode postcode street zip zipcode addressline".split()),
    "location": frozenset("lat latitude lng lon longitude".split()),
    "email": frozenset("email mail".split()),
}
_PLACES = WHO | {"billing", "delivery", "home", "postal", "shipping"}
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")


def field_kind(name: str) -> str | None:
    """What a field with this name says about a person, if anything."""
    words = [word.lower() for word in _WORDS.findall(name)]
    if not words:
        return None
    last, before = words[-1], words[-2] if len(words) > 1 else ""
    endings = {last, before + last, "".join(words[-3:])}
    if endings & ACCOUNTS and (last not in WHO or len(words) == 1):
        return "account"
    for kind, names in KINDS.items():
        if endings & names:
            return kind
    if last == "name" and before in WHO | NAME_PARTS:
        return "person"
    if last == "id" and before in WHO | {"session", "device"}:
        return "id"
    if last == "address" and before in _PLACES:
        return "address"
    if last == "number" and before in ("phone", "mobile"):
        return "phone"
    if last == "number" and before in ("passport", "tax", "insurance"):
        return "national_id"
    return "person" if len(words) == 1 and last in WHO else None


JSON = re.compile(
    r'"(?P<key>[\w.$-]{1,80})"\s*:\s*(?:"(?P<value>(?:[^"\\\n]|\\.)*)"|(?P<bare>-?\d[\d.]*))'
)
# JSON inside a JSON text, as many log collectors write it.
ESCAPED_JSON = re.compile(r'\\"(?P<key>[\w.$-]{1,80})\\"\s*:\s*\\"(?P<value>[^"\\\n]*)\\"')
PAIR = re.compile(
    r"(?<![\w.])(?P<key>[A-Za-z][\w.-]{0,80})="
    r"(?:\"(?P<value>[^\"\n]*)\"|'(?P<other>[^'\n]*)'|(?P<bare>[^\s,;&\"'<>\])}]+))"
)
_KEY = r"(?<![\w\"'])(?P<key>[A-Za-z][A-Za-z_-]{1,30}(?: [A-Za-z]{2,20})?)[ \t]*:[ \t]+"
LABEL = re.compile(
    _KEY + r"(?P<value>[^\W\d_][\w.'\u2019@-]*(?:[ ][^\W\d_][\w'\u2019-]*){0,3}|-?\d(?:[\w.-]*\w)?)"
)
# Values that need the rest of the line: 'Home address: 1 High Street, Leeds'.
LABELLED_LINE = re.compile(_KEY + r"(?P<value>(?=[^\n]*\d)[^\n]{1,200})")
LINE_KINDS = frozenset(("address", "birth", "national_id", "phone"))

# /customers/C-10442/orders
PATH_ID = re.compile(
    r"(?i)/(?:accounts|customers|employees|guests|members|patients|people|persons|users)/"
    r"(?P<value>(?!v\d+\b)(?=[\w-]*\d)[\w-]+)"
)

# --- accounts and people without a field ----------------------------------------------

HOME = re.compile(r"(?:[\\/]{1,2}Users[\\/]{1,2}|/home/)(?P<value>[^\\/\s\"':<>]{2,60})")
# // TODO(anna): and @author Anna Kovács
MARK = re.compile(
    r"(?i)(?:@author[ ]+|\b(?:TODO|FIXME|HACK|XXX)\()(?P<value>[^\W\d_][\w.'\u2019 -]{1,60}?)"
    r"(?=\)|[ ]*(?:$|<|\n|\*/))",
    re.M,
)
# 'failed for user "anna"', 'user anna.kovacs' and 'user anna logged in'
USER = re.compile(
    r"(?i)\b(?:user|customer|login|account)[ ]"
    r"(?:(?P<quote>[\"'`])(?P<value>[^\"'`\n]{2,80})(?P=quote)"
    r"|(?P<other>[a-z][\w-]*[.\d][\w.-]*\w)"
    r"|(?P<bare>[a-z][\w-]{2,})(?=[ ](?:logged|signed|not found|locked|disabled|deleted)\b))"
)
# Not '@shop/events', which is a package.
MENTION = re.compile(r"(?<![\w@./>\"'])@(?P<value>[A-Za-z][\w-]*(?:\.[\w-]+)*)(?![\w/-])")

NAME = r"[^\W\d_a-z][^\W\d_]*(?:['\u2019-][^\W\d_]+)*"
TITLE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof|Herr|Frau|Mme|Monsieur|Madame|Señor|Señora)\.?[ ]"
    rf"(?P<value>{NAME}(?:[ ]{NAME})?)"
)
GREETING = re.compile(
    rf"\b(?:[Hh]i|[Hh]ello|[Hh]ey|[Dd]ear|[Tt]hanks,?|[Cc][Cc]:?)[ ](?P<value>{NAME}(?:[ ]{NAME})?)"
)
# Two capitalized words where a person usually stands, even if no list knows them.
CUE = re.compile(
    r"\b(?:[Bb]y|[Aa]sk(?:ed)?|[Tt]old|[Cc]all(?:ed)?|[Cc]ontact(?:ed)?|[Cc]ustomer|[Cc]olleague"
    r"|[Uu]ser|[Pp]atient|[Ee]mployee|[Tt]o|[Ff]rom|[Ff]or|[Ww]ith|[Aa]nd)[ ]"
    rf"(?P<value>{NAME}[ ]{NAME})(?![\w-])"
)
SPEAKER = re.compile(
    rf"\b(?P<value>{NAME}[ ]{NAME})(?=[ ](?:said|says|wrote|asked|reported|confirmed|agreed|called"
    r"|replied|complained|commented|(?:cannot|can't|could not|couldn't|was unable to)[ ]"
    r"(?:log|sign|see|find|open|pay|order|access|reach)))"
)

# Senders that are a function of a company. Their names are ordinary words.
ROLE = re.compile(
    r"(?i)(?:^|[\W_])(?:support|help ?desk|service|services|desk|office|info|hello|contact|sales"
    r"|billing|invoices?|orders?|accounts?|accounting|finance|marketing|legal|privacy|security"
    r"|hr|jobs|careers|press|news|newsletter|no[-_. ]?reply|donotreply|mailer|postmaster"
    r"|webmaster|admin|alerts?|notifications?|updates|system|robot|automation|all|everyone)"
    r"(?:$|[\W_])"
)
# A team is not a person, and who owns something is worth knowing.
GROUP = re.compile(r"(?i)(?:^|[\W_])(?:team|squad|group|crew|department|guild|bot)s?(?:$|[\W_])")

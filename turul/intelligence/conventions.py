"""Framework conventions, as data. Names are compared by ``plain``: lower case, no separators.

Adding support for another library normally means adding its method or annotation
names here, not writing code.
"""

from __future__ import annotations

import re


def plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


# --- behaviour ----------------------------------------------------------------

AUTHORIZATION = re.compile(
    r"^(authorize\w*|preauthorize|postauthorize|secured|rolesallowed|useguards|"
    r"\w*(loginrequired|permission|requireauth|requiresauth|requirelogin|requirerole|"
    r"requiresrole|authenticated|jwtrequired|currentuser|verifytoken|ensureauth)\w*)$"
)
ANONYMOUS = {"allowanonymous", "permitall", "anonymousallowed"}
TEST = {"fact", "theory", "test", "testmethod", "testcase", "parameterizedtest", "repeatedtest"}
TEST_CALLS = {"it", "test"}

TRANSACTION = {
    "begintransaction",
    "begintransactionasync",
    "begintx",
    "begin",
    "beginnested",
    "transaction",
    "transactional",
    "transactionscope",
    "atomic",
    "withtransaction",
    "runintransaction",
    "executeintransaction",
}
LOCK = {"lock", "rlock", "acquire", "runexclusive", "waitasync", "synchronized", "enterscope"}
LOCK_TYPES = {"lock", "rlock", "semaphore", "mutex", "asynclock", "semaphoreslim"}
CANCELLATION = {"cancellationtoken", "abortsignal", "context", "canceltoken"}
WRITE = re.compile(
    r"^(insert|update|delete|save|store|persist|remove|upsert|write|execute|put|create(?!d)|append)"
)
SQL_WRITE = re.compile(r"^\s*(insert\s+into|update\s|delete\s+from|merge\s+into)", re.I)

# --- types --------------------------------------------------------------------

# Wrappers whose value is what a caller works with after awaiting or unwrapping.
TRANSPARENT = {
    "task",
    "valuetask",
    "promise",
    "optional",
    "awaitable",
    "coroutine",
    "completablefuture",
    "future",
    "mono",
    "actionresult",
    "responseentity",
    "readonly",
    "partial",
    "required",
    "annotated",
    "final",
    "lazy",
}
# Wrappers that carry a message in one of the BOX_MEMBERS.
BOXES = {"consumecontext", "message", "consumerrecord", "envelope", "cloudevent"}
BOX_MEMBERS = {"message", "value", "body", "payload", "data"}
LISTS = {
    "list",
    "ilist",
    "ienumerable",
    "ireadonlylist",
    "array",
    "set",
    "hashset",
    "collection",
    "icollection",
    "sequence",
    "iterable",
    "tuple",
    "ireadonlycollection",
    "frozenset",
}
MAPS = {"dict", "dictionary", "idictionary", "map", "hashmap", "record", "mapping"}
VALUE_CLASSES = {
    **dict.fromkeys(
        (
            "string",
            "str",
            "char",
            "guid",
            "uuid",
            "datetime",
            "datetimeoffset",
            "date",
            "uri",
            "instant",
            "localdate",
            "zoneddatetime",
            "offsetdatetime",
            "text",
        ),
        "string",
    ),
    **dict.fromkeys(
        (
            "int",
            "long",
            "short",
            "byte",
            "uint",
            "ulong",
            "float",
            "double",
            "decimal",
            "number",
            "bigint",
            "integer",
            "bigdecimal",
            "biginteger",
            "int8",
            "int16",
            "int32",
            "int64",
            "uint8",
            "uint16",
            "uint32",
            "uint64",
            "float32",
            "float64",
        ),
        "number",
    ),
    **dict.fromkeys(("bool", "boolean"), "boolean"),
    **dict.fromkeys(LISTS, "list"),
    **dict.fromkeys(MAPS, "map"),
}

# --- serialization --------------------------------------------------------------

# Calls that return the wire form of their first argument.
SERIALIZE = {
    "serialize",
    "serializetoutf8bytes",
    "serializeobject",
    "stringify",
    "dumps",
    "marshal",
    "writevalueasstring",
    "writevalueasbytes",
    "asdict",
    "frombytes",
    "from",
}
# Calls that return the wire form of their receiver.
SERIALIZE_SELF = {"modeldump", "modeldumpjson", "encode", "tojson", "getbytes", "dict", "json"}
WIRE_NAMES = {"jsonpropertyname", "jsonproperty", "serializedname", "datamember"}

# --- messages -----------------------------------------------------------------

PUBLISH = {
    "publish",
    "publishasync",
    "publishmessage",
    "send",
    "sendasync",
    "sendmessage",
    "sendandwait",
    "produce",
    "produceasync",
    "emit",
    "convertandsend",
}
SUBSCRIBE = {"subscribe", "subscribeasync", "subscriber", "on", "addlistener", "consume"}
SUBSCRIBE_ANNOTATIONS = {
    "kafkalistener",
    "rabbitlistener",
    "jmslistener",
    "sqslistener",
    "eventpattern",
    "messagepattern",
    "topic",
}
TYPED_CONSUMERS = {"iconsumer", "ihandlemessages"}
TOPIC_ARGUMENTS = ("topic", "topics", "queue", "queues", "channel", "subject")
PAYLOAD_ARGUMENTS = ("value", "payload", "message", "body", "event", "data")
TOPIC = re.compile(r"^[A-Za-z0-9]+([._/:-][A-Za-z0-9*#{}]+)+$")

# --- HTTP ---------------------------------------------------------------------

VERBS = ("get", "post", "put", "patch", "delete", "head", "options")
ROUTE_ANNOTATIONS = {
    **{f"http{verb}": verb.upper() for verb in VERBS},
    **{f"{verb}mapping": verb.upper() for verb in VERBS},
}
ROUTE_PREFIXES = {"route", "requestmapping", "controller"}
ROUTERS = re.compile(r"(app|router|server|routes|api|mux|blueprint|bp|group)$")
CLIENTS = re.compile(r"(http|axios|client|session|requests|httpx|api|fetcher|resttemplate)$")
REQUESTS = {
    "getasync": "GET",
    "getstringasync": "GET",
    "getstreamasync": "GET",
    "getfromjsonasync": "GET",
    "postasync": "POST",
    "postasjsonasync": "POST",
    "putasync": "PUT",
    "putasjsonasync": "PUT",
    "patchasync": "PATCH",
    "patchasjsonasync": "PATCH",
    "deleteasync": "DELETE",
    "deletefromjsonasync": "DELETE",
    "getforobject": "GET",
    "getforentity": "GET",
    "postforobject": "POST",
    "postforentity": "POST",
}

# --- configuration --------------------------------------------------------------

CONFIG_CALLS = {"getenvironmentvariable", "getenv", "lookupenv"}
CONFIG_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")


def route(text: str) -> str | None:
    """Normalize a route or URL to a comparable path, for example ``/orders/{}``."""
    text = re.sub(r"^(\{\}|[a-z]+://[^/]*)(?=/|$)", "", text.strip())
    text = re.split(r"[?#]", text, maxsplit=1)[0]
    parts = [part for part in text.split("/") if part]
    if not parts and not text.startswith("/"):
        return None
    normalized = []
    for part in parts:
        if re.match(r"^(\{.*\}|<.*>|:\w+)$", part):
            part = "{}"
        normalized.append(part.lower())
    return "/" + "/".join(normalized)


def same_route(endpoint: str, request: str) -> bool:
    ours, theirs = endpoint.split("/"), request.split("/")
    return len(ours) == len(theirs) and all(
        a == b or a == "{}" for a, b in zip(ours, theirs, strict=True)
    )

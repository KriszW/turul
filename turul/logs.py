"""Structured logs that can only contain what is on a short list.

Messages are written by Turul. Exceptions are reduced to their type, because their
text can repeat a URL, a query, a credential or source code.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

FIELDS = (
    "review",
    "state",
    "code",
    "kind",
    "where",
    "seconds",
    "method",
    "route",
    "status",
    "request",
    "worker",
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        own = record.name.startswith("turul")
        body = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            # Libraries format URLs and values into their messages.
            "message": record.getMessage() if own else "library message withheld",
        }
        for name in FIELDS:
            if own and name in record.__dict__:
                body[name] = str(record.__dict__[name])
        if record.exc_info and record.exc_info[0]:
            body["kind"] = record.exc_info[0].__name__
        return json.dumps(body)


def failure(error: BaseException) -> dict[str, str]:
    """The type and place of an unexpected error, without its text."""
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    where = ""
    if trace:
        code = trace.tb_frame.f_code
        where = f"{code.co_filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{trace.tb_lineno}"
    return {"kind": type(error).__name__, "where": where}


def configure(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    logging.getLogger("turul").setLevel(level)

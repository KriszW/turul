"""Logs are sensitive too: only listed fields and our own words may appear."""

import json
import logging
import sys

from turul.logs import JsonFormatter, failure


def line(name, message, *arguments, error=None, **extra):
    record = logging.LogRecord(name, logging.INFO, "x.py", 1, message, arguments, error)
    record.__dict__.update(extra)
    return json.loads(JsonFormatter().format(record))


def test_only_listed_fields_are_written():
    found = line("turul.worker", "review finished", review="r1", token="secret", body="class X")
    assert found["message"] == "review finished" and found["review"] == "r1"
    assert set(found) == {"time", "level", "logger", "message", "review"}


def test_library_messages_are_withheld():
    found = line("httpx", "GET https://host/?token=%s", "secret", review="secret")
    assert "secret" not in json.dumps(found) and found["logger"] == "httpx"


def test_exceptions_are_reduced_to_type_and_place():
    try:
        raise ValueError("password=hunter2")
    except ValueError as error:
        found = line("turul.api", "failed", error=sys.exc_info(), **failure(error))
    assert found["kind"] == "ValueError" and found["where"].startswith("test_logs.py:")
    assert "hunter2" not in json.dumps(found)

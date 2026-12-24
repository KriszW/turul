import json

import pytest

from turul.privacy import Aliases


def test_session_scoped_projection():
    value = "person@example.invalid"
    changes = [{"kind": "type", "path": value, "impact": [value]}]
    issues = [
        {
            "rule": "changed_field_type",
            "severity": "high",
            "path": value,
            "detail": value,
            "evidence": [value],
        }
    ]
    session = Aliases()
    safe = session.project(changes, issues)
    assert value not in json.dumps(safe)
    assert safe == session.project(changes, issues)
    assert safe != Aliases().project(changes, issues)
    assert safe["changes"][0]["affected"] == safe["candidates"][0]["evidence"]
    assert session.replace("person", value) != session.replace("email", value)
    with pytest.raises(ValueError):
        session.replace("secret", value)


def test_unknown_vocabulary_denied():
    with pytest.raises(ValueError):
        Aliases().project([{"kind": "raw@example.invalid", "path": "file", "impact": []}], [])

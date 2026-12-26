import pytest
from pydantic import ValidationError

from turul.contracts import LookupRequest, PendingFile


def request(tool="impact", **changes):
    lookup = {"tool": tool, "reference": "main", "sources": ["orders"]}
    return LookupRequest.model_validate({"profile": "backend", "lookup": lookup} | changes)


def test_files_that_were_never_committed_belong_to_a_check_of_their_impact():
    pending = [{"path": "src/a.py", "text": "1"}, {"path": "src/b.py", "text": None}]
    assert [file.text for file in request(pending=pending).pending] == ["1", None]
    with pytest.raises(ValidationError, match="impact"):
        request("open", pending=pending)


@pytest.mark.parametrize(
    "changes",
    [
        {"profile": "../other"},
        {"model": "expensive"},
        {"lookup": {"tool": "delete", "reference": "main"}},
        {"lookup": {"tool": "impact", "reference": "a" * 1101}},
        {"pending": [{"path": "a.py", "text": "1"}, {"path": "a.py", "text": None}]},
        {"pending": [{"path": "../a.py", "text": "1"}]},
        {"pending": [{"path": "/etc/passwd", "text": "1"}]},
    ],
)
def test_malformed_requests_are_rejected(changes):
    with pytest.raises(ValidationError):
        request(**changes)


def test_pending_files_are_bounded_in_total():
    files = [PendingFile(path=f"{i}.py", text="x" * 1_000_000) for i in range(6)]
    assert len(request(pending=files[:5]).pending) == 5
    with pytest.raises(ValidationError):
        request(pending=files)

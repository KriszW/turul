import pytest
from pydantic import ValidationError

from turul.contracts import PendingFile, ReviewRequest


def request(**changes):
    return ReviewRequest.model_validate(
        {"profile": "backend", "selection": {"base": "main", "head": "feature/x"}} | changes
    )


def test_a_request_accepts_a_change_number_or_two_revisions():
    assert request().selection.head == "feature/x"
    assert request(selection={"change": 42}).selection.change == 42
    assert request(related={"web": {"head": "main"}}).related["web"].base is None


@pytest.mark.parametrize(
    "changes",
    [
        {"selection": {}},
        {"selection": {"head": "feature"}},
        {"selection": {"change": 1, "head": "x"}},
        {"selection": {"change": 0}},
        {"selection": {"base": "--upload-pack=x", "head": "y"}},
        {"selection": {"base": "a b", "head": "y"}},
        {"related": {"web": {"base": "main"}}},
        {"tickets": ["../secret"]},
        {"profile": "../other"},
        {"model": "expensive"},
        {"pending": [{"path": "a.py", "text": "1"}, {"path": "a.py", "text": None}]},
    ],
)
def test_malformed_requests_are_rejected(changes):
    with pytest.raises(ValidationError):
        request(**changes)


def test_pending_files_are_bounded_in_total():
    files = [PendingFile(path=f"{i}.py", text="x" * 1_000_000) for i in range(6)]
    with pytest.raises(ValidationError):
        request(pending=files)

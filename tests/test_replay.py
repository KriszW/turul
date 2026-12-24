import json
import subprocess
import sys

import pytest

from turul.replay import Case


@pytest.mark.parametrize(
    "expected,status",
    [(None, 1), (["app/file.py:1:removed_symbol"], 1), ([], 0)],
)
def test_replay_check_rejects_empty_suites_and_misses(tmp_path, expected, status):
    suite = tmp_path / "cases.jsonl"
    case = Case(before={}, after={}, expected=expected or [])
    suite.write_text(case.model_dump_json() if expected is not None else "")
    result = subprocess.run(
        [sys.executable, "-m", "turul.replay", "--check", suite],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == status
    assert json.loads(result.stdout)["missed"] == int(bool(expected))

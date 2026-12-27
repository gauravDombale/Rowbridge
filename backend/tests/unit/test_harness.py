"""The harness on its own. Phase 5 tests the locked container around it."""

import json
import subprocess
import sys

from rowbridge.settings import ENV_FILE

HARNESS = ENV_FILE.parent / "sandbox" / "harness.py"

CODE = """
def transform(values):
    if values["a"] == "boom":
        raise ValueError
    return 7 if values["a"] == "number" else values["a"].upper()
"""


def test_returns_one_result_per_row() -> None:
    job = {"code": CODE, "rows": [{"a": "x"}, {"a": "boom"}, {"a": "number"}]}
    result = subprocess.run(
        [sys.executable, "-I", "-S", HARNESS],
        input=json.dumps(job),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == [
        {"value": "X", "error": None},
        {"value": None, "error": "ValueError"},
        {"value": None, "error": "not_a_string"},
    ]

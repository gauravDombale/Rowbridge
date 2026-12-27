"""The quick filter and the checks on what comes back. The box itself is tested in Docker."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from rowbridge.core.recipe import PythonCode
from rowbridge.sandbox_client import (
    CodeRefused,
    SandboxClient,
    SandboxFailed,
    check_code,
    check_results,
)
from tests.conftest import MakeSettings

GOOD = '''
"""Joins the parts."""
import re
from datetime import date

PATTERN = re.compile("[a-z]+")

def helper(text):
    return text.upper()

def transform(values):
    return helper(values["a"])
'''


def with_line(line: str) -> str:
    return f"def transform(values):\n    {line}\n    return None\n"


def test_ordinary_code_passes() -> None:
    check_code(GOOD)


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("import os\n" + GOOD, "import"),
        ("import re, sys\n" + GOOD, "import"),
        ("from subprocess import run\n" + GOOD, "import"),
        ("from . import x\n" + GOOD, "import"),
        ("from os.path import join\n" + GOOD, "import"),
        (with_line("import socket"), "import"),
        (with_line("().__class__.__bases__"), "dunder"),
        (with_line("__import__('os')"), "dunder"),
        (with_line("from re import __loader__"), "dunder"),
        ("print('hi')\n" + GOOD, "top_level"),
        ("while True: pass\n" + GOOD, "top_level"),
        ("class A: pass\n" + GOOD, "top_level"),
        ("def other(values): return None", "no_transform"),
        ("def transform(values)", "syntax"),
        ("\0", "syntax"),
        ("x = " + "(" * 5000, "syntax"),
        ("\n" * 60 + "def transform(values): return None", "too_long"),
    ],
)
def test_what_has_no_place_in_a_transform(code: str, reason: str) -> None:
    with pytest.raises(CodeRefused, match=reason):
        check_code(code)


class TestResults:
    def test_values_errors_and_blanks(self) -> None:
        results = [{"value": "a"}, {"value": None}, {"error": "KeyError"}, {"value": 5}]
        outcomes = check_results([*results, {"value": "x" * 500}], 5)
        assert [(o.value, o.error) for o in outcomes] == [
            ("a", None), (None, None), (None, "code_failed"), (None, "bad_result"),
            (None, "bad_result"),
        ]  # fmt: skip

    @pytest.mark.parametrize("results", [None, {}, [], [{"value": "a"}, {"value": "b"}], ["a"]])
    def test_other_shapes_are_a_failure_of_the_box(self, results: Any) -> None:
        with pytest.raises(SandboxFailed):
            check_results(results, 1)


class TestClient:
    OP = PythonCode(sources=["a"], code=GOOD)

    def client(
        self, make_settings: MakeSettings, answer: Callable[[httpx.Request], httpx.Response]
    ) -> SandboxClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        return SandboxClient(make_settings(runner_token="secret-token"), http)

    async def test_blank_rows_stay_here_and_others_go_in_batches(
        self, make_settings: MakeSettings
    ) -> None:
        sizes = []

        def answer(request: httpx.Request) -> httpx.Response:
            assert request.headers["X-Runner-Token"] == "secret-token"
            rows = json.loads(request.content)["rows"]
            sizes.append(len(rows))
            results = [{"value": row["a"].upper()} for row in rows]
            return httpx.Response(200, json={"failed": None, "results": results})

        rows = [{"a": "n/a" if i % 3 == 0 else f"v{i}", "secret": "stays"} for i in range(900)]
        outcomes = await self.client(make_settings, answer).run(self.OP, rows)
        assert sizes == [500, 100]
        assert [o.value for o in outcomes[:3]] == [None, "V1", "V2"]

    async def test_a_stopped_box_is_the_codes_fault(self, make_settings: MakeSettings) -> None:
        def answer(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"failed": "timeout", "results": []})

        (outcome,) = await self.client(make_settings, answer).run(self.OP, [{"a": "x"}])
        assert outcome.error == "code_failed"

    @pytest.mark.parametrize("status", [401, 429, 500])
    async def test_a_runner_that_refuses_is_a_failure(
        self, make_settings: MakeSettings, status: int
    ) -> None:
        client = self.client(make_settings, lambda _: httpx.Response(status, text="no"))
        with pytest.raises(SandboxFailed):
            await client.run(self.OP, [{"a": "x"}])

    async def test_refused_code_is_never_sent(self, make_settings: MakeSettings) -> None:
        def answer(_: httpx.Request) -> httpx.Response:
            raise AssertionError("the runner was called")

        op = PythonCode(sources=["a"], code="import os")
        with pytest.raises(CodeRefused):
            await self.client(make_settings, answer).run(op, [{"a": "x"}])

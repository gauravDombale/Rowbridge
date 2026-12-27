"""Talks to the sandbox runner. Generated code is never executed in this process."""

import ast
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

import httpx

from rowbridge.core.recipe import PythonCode
from rowbridge.core.schema import is_blank
from rowbridge.core.validate import Outcome, fail
from rowbridge.settings import Settings

ALLOWED_IMPORTS = {"re", "datetime", "decimal", "string", "unicodedata"}
MAX_LINES = 60
MAX_ROWS_PER_CALL = 500
MAX_VALUE_CHARS = 500
# A little over the runner's own limit of 15 seconds and a place in its queue
TIMEOUT_SECONDS = 60


class CodeRefused(Exception):
    """The quick filter found something that has no place in a transform."""


class SandboxFailed(Exception):
    """The box did not return usable results."""


class Sandbox(Protocol):
    async def run(self, op: PythonCode, rows: Sequence[Mapping[str, str]]) -> list[Outcome]: ...


def check_code(code: str) -> None:
    """Layer 1, a quick filter. The container is the real boundary, so this need not be perfect."""
    if len(code.splitlines()) > MAX_LINES:
        raise CodeRefused("too_long")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as problem:
        raise CodeRefused("syntax") from problem
    for node in tree.body:
        constant = isinstance(node, ast.Assign | ast.AnnAssign)
        text = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not (
            constant or text or isinstance(node, ast.Import | ast.ImportFrom | ast.FunctionDef)
        ):
            raise CodeRefused("top_level")
    for child in ast.walk(tree):
        _check_node(child)
    functions = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    if "transform" not in functions:
        raise CodeRefused("no_transform")


def _check_node(node: ast.AST) -> None:
    names: list[str] = []
    match node:
        case ast.Import():
            if any(alias.name not in ALLOWED_IMPORTS for alias in node.names):
                raise CodeRefused("import")
        case ast.ImportFrom():
            if node.level or node.module not in ALLOWED_IMPORTS:
                raise CodeRefused("import")
            names = [alias.name for alias in node.names]
        case ast.Name():
            names = [node.id]
        case ast.Attribute():
            names = [node.attr]
        case ast.FunctionDef():
            names = [node.name]
        case ast.arg():
            names = [node.arg]
        case ast.keyword():
            names = [node.arg or ""]
        case _:
            pass
    if any(name.startswith("__") for name in names):
        raise CodeRefused("dunder")


class SandboxClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        self.url = f"{settings.runner_url}/run"
        self.token = settings.runner_token.get_secret_value()

    async def run(self, op: PythonCode, rows: Sequence[Mapping[str, str]]) -> list[Outcome]:
        """One result for each row. Rows whose cells are all blank are null and never sent."""
        check_code(op.code)
        outcomes = [Outcome()] * len(rows)
        filled = [i for i, row in enumerate(rows) if not all(is_blank(row[s]) for s in op.sources)]
        for start in range(0, len(filled), MAX_ROWS_PER_CALL):
            batch = filled[start : start + MAX_ROWS_PER_CALL]
            cells = [{source: rows[i][source] for source in op.sources} for i in batch]
            for i, outcome in zip(batch, await self._call(op.code, cells), strict=True):
                outcomes[i] = outcome
        return outcomes

    async def _call(self, code: str, cells: list[dict[str, str]]) -> list[Outcome]:
        try:
            response = await self.client.post(
                self.url,
                json={"code": code, "rows": cells},
                headers={"X-Runner-Token": self.token},
            )
            response.raise_for_status()
            reply = response.json()
            if reply["failed"]:
                # Stopped for time, memory or output. That is the code's fault, not the runner's
                return [fail("code_failed")] * len(cells)
            results = reply["results"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as problem:
            raise SandboxFailed(type(problem).__name__) from problem
        return check_results(results, len(cells))


def check_results(results: Any, count: int) -> list[Outcome]:
    """The box's output is untrusted too: one short string, null or error for each row."""
    if not isinstance(results, list) or len(results) != count:
        raise SandboxFailed("wrong_count")
    outcomes = []
    for result in results:
        if not isinstance(result, dict):
            raise SandboxFailed("wrong_shape")
        value, error = result.get("value"), result.get("error")
        if error is not None:
            outcomes.append(fail("code_failed"))
        elif value is None or (isinstance(value, str) and len(value) < MAX_VALUE_CHARS):
            outcomes.append(Outcome(value))
        else:
            outcomes.append(fail("bad_result"))
    return outcomes

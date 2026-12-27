"""The sandbox runner: starts one locked, throwaway container for each piece of generated code.

This is the only service that can reach Docker, which means control of the whole host. So it stays
small, and the caller chooses nothing but the code and the rows.
"""

import asyncio
import json
import os
import secrets
import uuid
from asyncio.subprocess import DEVNULL, PIPE, Process
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

IMAGE = "rowbridge-sandbox"
TIME_LIMIT_SECONDS = 15
KILL_LIMIT_SECONDS = 20
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_VALUE_CHARS = 500
BOXES_AT_ONCE = 2
# Docker's own exit codes: it could not start the box, so the code never ran
DOCKER_FAILED = {125, 126, 127}


def read_config() -> tuple[str, str]:
    """The token and the runtime. Stops the service when they are not safe."""
    token = os.environ.get("RUNNER_TOKEN", "")
    runtime = os.environ.get("SANDBOX_RUNTIME", "")
    if runtime not in {"runc", "runsc"}:
        raise SystemExit("SANDBOX_RUNTIME must be runc or runsc.")
    if not token:
        raise SystemExit("RUNNER_TOKEN is not set.")
    if os.environ.get("APP_ENV") == "production":
        if runtime != "runsc":
            raise SystemExit("In production SANDBOX_RUNTIME must be runsc.")
        if token == "change-me":
            raise SystemExit("In production RUNNER_TOKEN needs a real value.")
    return token, runtime


TOKEN, RUNTIME = read_config()
boxes = asyncio.Semaphore(BOXES_AT_ONCE)
app = FastAPI(title="Rowbridge runner", docs_url=None, redoc_url=None, openapi_url=None)


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Job(BaseModel):
    code: Annotated[str, Field(max_length=4000)]
    rows: Annotated[list[dict[str, str]], Field(min_length=1, max_length=500)]


class RowResult(BaseModel):
    value: str | None = None
    error: str | None = None


class Reply(BaseModel):
    """One result for each row, or the reason why the whole box was stopped or gave nothing."""

    failed: Literal["timeout", "too_much_output", "crashed", "bad_output"] | None = None
    results: list[RowResult] = []


def check_token(x_runner_token: Annotated[str, Header()] = "") -> None:
    if not secrets.compare_digest(x_runner_token.encode(), TOKEN.encode()):
        raise HTTPException(401, "wrong token")


@app.get("/healthz")
async def healthz() -> Health:
    return Health()


@app.post("/run", dependencies=[Depends(check_token)])
async def run(job: Job) -> Reply:
    async with boxes:
        return await run_box(job)


def box_command(name: str) -> list[str]:
    return [
        "docker", "run", "--rm", "-i", "--name", name, "--pull", "never",
        "--network", "none", "--ipc", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "32",
        "--memory", "128m", "--memory-swap", "128m", "--cpus", "0.5",
        "--user", "65534:65534", "--log-driver", "none", "--runtime", RUNTIME, IMAGE,
    ]  # fmt: skip


async def run_box(job: Job) -> Reply:
    name = f"rb-{uuid.uuid4()}"
    process = await asyncio.create_subprocess_exec(
        *box_command(name), stdin=PIPE, stdout=PIPE, stderr=DEVNULL
    )
    try:
        async with asyncio.timeout(TIME_LIMIT_SECONDS):
            _, output = await asyncio.gather(
                send(process, job.model_dump_json().encode()), read_some(process)
            )
            if output is None:
                return Reply(failed="too_much_output")
            code = await process.wait()
    except TimeoutError:
        return Reply(failed="timeout")
    finally:
        if process.returncode is None:
            await asyncio.shield(kill(name, process))
    if code in DOCKER_FAILED:
        raise HTTPException(503, "the sandbox could not start")
    if code != 0:
        return Reply(failed="crashed")
    return check_output(output, len(job.rows))


async def send(process: Process, data: bytes) -> None:
    assert process.stdin is not None
    try:
        process.stdin.write(data)
        await process.stdin.drain()
        process.stdin.close()
    except BrokenPipeError, ConnectionResetError:
        pass  # The box ended before it read everything. Its exit code says more


async def read_some(process: Process) -> bytes | None:
    """The output, or None as soon as there is too much of it."""
    assert process.stdout is not None
    output = bytearray()
    while chunk := await process.stdout.read(65536):
        output += chunk
        if len(output) > MAX_OUTPUT_BYTES:
            return None
    return bytes(output)


async def kill(name: str, process: Process) -> None:
    """Ends the container itself. Ending only the `docker run` client would leave it running."""
    # Docker holds a dead container open until its output is read, so read on and throw it away
    rest = asyncio.create_task(discard(process))
    try:
        async with asyncio.timeout(KILL_LIMIT_SECONDS):
            while process.returncode is None:
                killer = await asyncio.create_subprocess_exec(
                    "docker", "kill", name, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL
                )
                if await killer.wait() == 0:
                    await process.wait()
                else:
                    # Not started yet, or already gone
                    await asyncio.sleep(0.2)
    except TimeoutError:
        process.kill()
        await process.wait()
    finally:
        rest.cancel()


async def discard(process: Process) -> None:
    assert process.stdout is not None
    while await process.stdout.read(65536):
        pass


def check_output(output: bytes, count: int) -> Reply:
    """The box may print anything at all, so nothing in its output is taken on trust."""
    try:
        results: Any = json.loads(output)
    except ValueError, RecursionError:
        return Reply(failed="bad_output")
    if not isinstance(results, list) or len(results) != count:
        return Reply(failed="bad_output")
    return Reply(results=[check_result(result) for result in results])


def check_result(result: Any) -> RowResult:
    if not isinstance(result, dict):
        return RowResult(error="bad_result")
    value, error = result.get("value"), result.get("error")
    if isinstance(error, str):
        return RowResult(error=error[:60])
    if value is None or (isinstance(value, str) and len(value) < MAX_VALUE_CHARS):
        return RowResult(value=value)
    return RowResult(error="bad_result")

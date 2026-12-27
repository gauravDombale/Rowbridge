"""Runs every development process in one terminal and stops them all on Ctrl+C.

Uses only what works the same on macOS and Linux.
"""

import asyncio
import os
import shlex
import signal
import socket
import sys
from asyncio.subprocess import PIPE, STDOUT, Process
from dataclasses import dataclass

from rowbridge.settings import ROOT, get_settings

STOP_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Service:
    name: str
    folder: str
    command: str
    port: int | None = None


SERVICES = (
    Service(
        "runner",
        "runner",
        "uv run uvicorn main:app --reload --port 8100 --no-access-log",
        port=8100,
    ),
    Service(
        "api",
        "backend",
        "uv run uvicorn rowbridge.api.app:create_app --factory --reload --reload-dir rowbridge"
        " --port 8000 --no-access-log",
        port=8000,
    ),
    Service("worker", "backend", "uv run rowbridge-worker"),
    Service("web", "web", "pnpm exec next dev --hostname localhost --port 3000", port=3000),
)


def port_is_taken(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            continue
    return False


async def compose(*args: str) -> int:
    process = await asyncio.create_subprocess_exec(
        "docker", "compose", *args, cwd=ROOT, start_new_session=True
    )
    return await process.wait()


def runner_env() -> dict[str, str]:
    """The runner gets the settings it needs from .env, and none of the other secrets."""
    settings = get_settings()
    return {
        "APP_ENV": settings.app_env,
        "RUNNER_TOKEN": settings.runner_token.get_secret_value(),
        "SANDBOX_RUNTIME": settings.sandbox_runtime,
    }


async def start(service: Service) -> Process:
    # This script's own virtual environment must not leak into the runner's
    env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    if service.name == "runner":
        env |= runner_env()
    # A session of its own lets us stop the whole tree, reloaders and children included
    return await asyncio.create_subprocess_exec(
        *shlex.split(service.command),
        cwd=ROOT / service.folder,
        env={**env, "PYTHONUNBUFFERED": "1"},
        stdout=PIPE,
        stderr=STDOUT,
        start_new_session=True,
    )


async def print_output(service: Service, process: Process) -> None:
    assert process.stdout is not None
    async for line in process.stdout:
        print(f"{service.name:>6} | {line.decode(errors='replace').rstrip()}", flush=True)


def signal_tree(process: Process, sig: signal.Signals) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError, PermissionError:
        pass  # Already gone. macOS answers EPERM for a group that is only a zombie


async def stop(process: Process) -> None:
    signal_tree(process, signal.SIGTERM)
    try:
        async with asyncio.timeout(STOP_TIMEOUT_SECONDS):
            await process.wait()
    except TimeoutError:
        pass
    signal_tree(process, signal.SIGKILL)
    await process.wait()


async def run_services(stop_requested: asyncio.Event) -> int:
    processes: dict[Service, Process] = {}
    printers: list[asyncio.Task[None]] = []
    try:
        for service in SERVICES:
            processes[service] = await start(service)
            printers.append(asyncio.create_task(print_output(service, processes[service])))

        exits = {asyncio.create_task(p.wait()): s for s, p in processes.items()}
        stopping = asyncio.create_task(stop_requested.wait())
        done, _ = await asyncio.wait({*exits, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if stopping in done:
            return 0
        stopping.cancel()
        for task in done & exits.keys():
            print(f"\n{exits[task].name} stopped by itself, so everything is stopping.")
        return 1
    finally:
        await asyncio.gather(*(stop(process) for process in processes.values()))
        await asyncio.gather(*printers)


async def main() -> int:
    taken = [service for service in SERVICES if service.port and port_is_taken(service.port)]
    if taken:
        for service in taken:
            print(f"Port {service.port} is already in use, and {service.name} needs it.")
        print("Stop the other program, then run `make dev` again.")
        return 1

    stop_requested = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_requested.set)

    try:
        if await compose("up", "--detach", "--wait", "db") != 0:
            print("The database did not start. The lines above say why.")
            return 1
        if stop_requested.is_set():
            return 0
        print("\nOpen http://localhost:3000 once web says it is ready. Ctrl+C stops everything.\n")
        return await run_services(stop_requested)
    finally:
        await compose("stop", "db")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

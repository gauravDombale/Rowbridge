import asyncio
import os
import shlex
import sys

import pytest

from scripts import dev

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]
QUIT = [sys.executable, "-c", "pass"]


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_stop_ends_the_process_and_its_children() -> None:
    parent = f"import subprocess; p = subprocess.Popen({SLEEP}); print(p.pid, flush=True); p.wait()"
    process = await dev.start(dev.Service("t", ".", shlex.join([sys.executable, "-c", parent])))
    assert process.stdout is not None
    child = int(await process.stdout.readline())
    assert is_running(child)

    await dev.stop(process)

    for _ in range(100):
        if not is_running(child):
            return
        await asyncio.sleep(0.05)
    pytest.fail("the child process is still running")


async def test_everything_stops_when_one_service_stops(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    services = (dev.Service("a", ".", shlex.join(SLEEP)), dev.Service("b", ".", shlex.join(QUIT)))
    monkeypatch.setattr(dev, "SERVICES", services)
    assert await dev.run_services(asyncio.Event()) == 1
    assert "b stopped by itself" in capsys.readouterr().out


async def test_ctrl_c_is_a_clean_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev, "SERVICES", (dev.Service("a", ".", shlex.join(SLEEP)),))
    stop_requested = asyncio.Event()
    stop_requested.set()
    assert await dev.run_services(stop_requested) == 0

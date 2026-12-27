"""What the queue does when things go wrong."""

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select, text

from rowbridge.agent.model import FakeMapper, MappingRequest, ModelResult
from rowbridge.connectors.postgres import PostgresConnector
from rowbridge.db.tables import Import, UsageCounter
from rowbridge.jobs import RETRIES, make_jobs
from tests.conftest import MakeSettings
from tests.integration.conftest import StartSystem, System, Visitor
from tests.integration.test_imports import PLAIN, contacts, ready_import

# Leaves out the periodic jobs, which the worker also queues when a minute starts
OURS = "WHERE task_name = 'run_import'"


class Crashing(FakeMapper):
    """Fails a number of times, the way a bug or a lost connection would."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def propose(self, req: MappingRequest) -> ModelResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("ana@example.com broke it")
        return await super().propose(req)


async def run_despite_waits(system: System) -> None:
    """Works off the queue, without sitting out the waits between retries."""
    for _ in range(RETRIES + 2):
        await system.work()
        async with system.worker.sessions.begin() as session:
            await session.execute(text("UPDATE procrastinate_jobs SET scheduled_at = NULL"))


async def test_a_job_that_fails_twice_still_finishes(start_system: StartSystem) -> None:
    mapper = Crashing(failures=2)
    async with start_system(mapper) as system, system.visitor() as visitor:
        import_id = (await visitor.upload(PLAIN)).json()["id"]
        await run_despite_waits(system)
        assert (await visitor.get(import_id))["status"] == "waiting"
        assert mapper.calls == 3
        async with system.worker.sessions() as session:
            assert await session.scalar(select(func.sum(UsageCounter.count))) == 2


async def test_the_last_failure_ends_the_import_cleanly(
    start_system: StartSystem, capsys: pytest.CaptureFixture[str]
) -> None:
    async with start_system(Crashing(failures=99)) as system, system.visitor() as visitor:
        import_id = (await visitor.upload(PLAIN)).json()["id"]
        await run_despite_waits(system)
        view = await visitor.get(import_id)
        assert (view["status"], view["error"]["code"]) == ("failed", "internal")
        async with system.worker.sessions() as session:
            jobs = await session.execute(
                text(f"SELECT status, attempts FROM procrastinate_jobs {OURS}")
            )
            assert jobs.all() == [("failed", RETRIES + 1)]
    # The error's message quoted a cell, so only its type may be logged
    assert "ana@example.com" not in capsys.readouterr().out


async def test_a_failed_load_can_be_pressed_again(
    system: System, visitor: Visitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = await ready_import(visitor)

    async def broken(*_: Any) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(PostgresConnector, "load", broken)
        await visitor.client.post(f"/imports/{view['id']}/load", json={"destination": "postgres"})
        await run_despite_waits(system)
    failed = await visitor.get(view["id"])
    assert (failed["status"], failed["last_load"]["status"]) == ("partly_loaded", "failed")
    assert (await visitor.load(view["id"]))["status"] == "loaded"
    assert await contacts(system) == 2


async def test_a_second_click_does_not_load_twice(visitor: Visitor) -> None:
    view = await ready_import(visitor)
    path = f"/imports/{view['id']}/load"
    first = await visitor.client.post(path, json={"destination": "postgres"})
    second = await visitor.client.post(path, json={"destination": "postgres"})
    assert (first.status_code, second.status_code) == (202, 409)


async def test_a_job_for_a_deleted_import_ends_quietly(system: System, visitor: Visitor) -> None:
    import_id = (await visitor.upload(PLAIN)).json()["id"]
    await visitor.client.delete(f"/imports/{import_id}")
    await system.work()
    async with system.worker.sessions() as session:
        assert await session.get(Import, uuid.UUID(import_id)) is None
        statuses = await session.scalars(text(f"SELECT status FROM procrastinate_jobs {OURS}"))
        assert list(statuses) == ["succeeded"]


async def test_an_upload_that_fails_leaves_no_job(system: System, visitor: Visitor) -> None:
    await visitor.upload("%PDF")
    async with system.worker.sessions() as session:
        for table in ("imports", "procrastinate_jobs"):
            assert await session.scalar(text(f"SELECT count(*) FROM {table}")) == 0


def test_the_clean_up_jobs_run_by_the_clock(make_settings: MakeSettings) -> None:
    tasks = make_jobs(make_settings()).periodic_registry.periodic_tasks.values()
    assert {(task.task.name, task.cron) for task in tasks} == {
        ("purge_expired", "0 * * * *"),
        ("retry_stalled", "* * * * *"),
    }


async def test_a_job_whose_worker_died_runs_again(system: System, visitor: Visitor) -> None:
    import_id = (await visitor.upload(PLAIN)).json()["id"]
    async with system.worker.sessions.begin() as session:
        # What a killed worker leaves behind
        await session.execute(text("UPDATE procrastinate_jobs SET status = 'doing'"))
    await system.work()
    assert (await visitor.get(import_id))["status"] == "queued"
    await system.retry_stalled()
    assert (await visitor.after_work(import_id))["status"] == "waiting"

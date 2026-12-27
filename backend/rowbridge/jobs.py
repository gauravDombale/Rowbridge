"""The background jobs, and the worker that runs them.

Jobs live in PostgreSQL through Procrastinate. One import's jobs share a lock, so they never run
at the same time. Every job can run twice without harm, because a restart can repeat it.
"""

import asyncio
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any

import httpx
import structlog
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from procrastinate import App, JobContext, PsycopgConnector, RetryStrategy
from procrastinate.manager import JobManager
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from rowbridge.agent.graph import Deps, Graph, apply_recipe, build_graph
from rowbridge.agent.model import MapperModel, make_mapper
from rowbridge.agent.store import ImportGone
from rowbridge.connectors.base import Connector, ContactRow, LoadResult
from rowbridge.connectors.hubspot import HubSpotConnector, make_client
from rowbridge.connectors.postgres import PostgresConnector
from rowbridge.core.recipe import FieldMapping, Recipe
from rowbridge.core.status import WrongMove
from rowbridge.db.engine import Sessions, make_engine, make_sessions
from rowbridge.db.imports import LOADABLE, clear_import, imports_past, move_import
from rowbridge.db.store import PostgresStore
from rowbridge.db.tables import Import, ImportRow, Load, LoadError, UsageCounter, Workspace
from rowbridge.sandbox_client import Sandbox, SandboxClient
from rowbridge.settings import RECORDINGS, Settings, get_settings
from rowbridge.telemetry import log, set_up_telemetry, step

IMPORTS_AT_ONCE = 2
RETRIES = 3
WORKSPACE_LIFE = timedelta(days=7)
STALLED_SECONDS = 60
# Waits of 4, 16 and 64 seconds
GROWING_WAITS = RetryStrategy(max_attempts=RETRIES, exponential_wait=4)


@dataclass(frozen=True)
class Worker:
    """What the jobs use."""

    settings: Settings
    sessions: Sessions
    mapper: MapperModel
    sandbox: Sandbox | None
    saver: AsyncPostgresSaver
    graph: Graph
    hubspot: httpx.AsyncClient | None = None

    def deps(self, store: PostgresStore) -> Deps:
        return Deps(
            store=store,
            mapper=self.mapper,
            sandbox=self.sandbox,
            allow_python=self.sandbox is not None,
            today=datetime.now(UTC).date(),
        )

    def store(self, import_id: uuid.UUID) -> PostgresStore:
        return PostgresStore(self.sessions, self.settings, import_id)

    def connector(self, load: Load, found: Import) -> Connector:
        if load.destination == "hubspot":
            if self.hubspot is None:
                raise ValueError("HubSpot is switched off on this worker")
            mapped = [
                field.target
                for field in map(FieldMapping.model_validate, found.mappings or [])
                if field.sources
            ]
            version = self.settings.hubspot_api_version
            return HubSpotConnector(self.hubspot, version, found.id, mapped)
        return PostgresConnector(self.sessions, found.workspace_id, found.id)


def make_jobs(settings: Settings) -> App:
    jobs = App(connector=PsycopgConnector(conninfo=settings.database_url))
    for name, work in IMPORT_JOBS.items():
        jobs.task(name=name, pass_context=True, retry=GROWING_WAITS)(work)
    purge_task = jobs.task(name="purge_expired", pass_context=True, queueing_lock="purge")
    jobs.periodic(cron="0 * * * *")(purge_task(purge_expired))
    stalled_task = jobs.task(name="retry_stalled", pass_context=True, queueing_lock="stalled")
    jobs.periodic(cron="* * * * *")(stalled_task(retry_stalled))
    return jobs


async def defer(
    jobs: App, session: AsyncSession, name: str, import_id: uuid.UUID, **arguments: str
) -> None:
    """Queues a job in the caller's transaction, so a change and its job are saved together."""
    raw = await (await session.connection()).get_raw_connection()
    task = jobs.configure_task(name, lock=str(import_id), connection=raw.driver_connection)
    await task.defer_async(import_id=str(import_id), **arguments)


type ImportJob = Callable[..., Awaitable[None]]

IMPORT_JOBS: dict[str, Callable[..., Any]] = {}


def import_job(name: str) -> Callable[[ImportJob], ImportJob]:
    """Makes a job for one import, with logs, retries and a clean end after the last one."""

    def register(work: ImportJob) -> ImportJob:
        @wraps(work)
        async def run(context: JobContext, import_id: str, **arguments: str) -> None:
            worker: Worker = context.additional_context["worker"]
            structlog.contextvars.clear_contextvars()
            structlog.contextvars.bind_contextvars(import_id=import_id)
            try:
                with step(f"job.{name}"):
                    await work(worker, uuid.UUID(import_id), **arguments)
            except ImportGone, WrongMove:
                log.info("import_gone", job=name)
            except Exception as problem:
                log.error("job_failed", job=name, attempt=context.job.attempts, exc_info=problem)
                if context.job.attempts >= RETRIES:
                    await end_in_failure(worker, uuid.UUID(import_id))
                # The type is enough. The message could quote a cell, and the queue would log it
                raise JobFailed(type(problem).__name__) from None

        IMPORT_JOBS[name] = run
        return work

    return register


class JobFailed(Exception):
    pass


async def end_in_failure(worker: Worker, import_id: uuid.UUID) -> None:
    """The last retry failed. A load keeps the import usable, anything else ends it."""
    async with worker.sessions.begin() as session:
        found = await session.get(Import, import_id)
        if found is None:
            return
        if found.status == "loading":
            unfinished = Load.import_id == import_id, Load.finished_at.is_(None)
            now = datetime.now(UTC)
            await session.execute(
                update(Load).where(*unfinished).values(status="failed", finished_at=now)
            )
            await move_import(session, import_id, "partly_loaded", "internal")
        else:
            await move_import(session, import_id, "failed", "internal")


@import_job("run_import")
async def run_import(worker: Worker, import_id: uuid.UUID) -> None:
    """Starts an import, carries on after a restart, or applies a person's edited mapping."""
    store = worker.store(import_id)
    status = await store.status()
    saved = await worker.graph.aget_state(_thread(import_id))
    if status == "queued" and not saved.values:
        await _run(worker, store, {"import_id": str(import_id)})
    elif saved.next and saved.next != ("ask",):
        await _run(worker, store, None)
    elif status == "applying":
        await _apply_edited(worker, store)


@import_job("resume_import")
async def resume_import(worker: Worker, import_id: uuid.UUID) -> None:
    """Carries on with the answers a person gave."""
    store = worker.store(import_id)
    saved = await worker.graph.aget_state(_thread(import_id))
    if saved.next == ("ask",):
        answers = await store.answers()
        asked = [question["id"] for question in saved.values["questions"]]
        if all(question_id in answers for question_id in asked):
            await _run(worker, store, Command(resume=answers))
    elif saved.next:
        await _run(worker, store, None)


def _thread(import_id: uuid.UUID) -> Any:
    return {"configurable": {"thread_id": str(import_id)}}


async def _run(worker: Worker, store: PostgresStore, start: Any) -> None:
    # Each step is saved before the next one starts, so a restart repeats one step at most
    await worker.graph.ainvoke(
        start, _thread(store.import_id), context=worker.deps(store), durability="sync"
    )


async def _apply_edited(worker: Worker, store: PostgresStore) -> None:
    async with worker.sessions() as session:
        found = await session.get(Import, store.import_id)
        mappings = found.mappings if found else None
    if mappings:
        fields = [FieldMapping.model_validate(mapping) for mapping in mappings]
        await apply_recipe(worker.deps(store), Recipe.model_construct(fields=fields))


@import_job("load_import")
async def load_import(worker: Worker, import_id: uuid.UUID, load_id: str) -> None:
    """Sends the ready rows to a destination and notes what happened to each."""
    async with worker.sessions() as session:
        load = await session.get(Load, uuid.UUID(load_id))
        found = await session.get(Import, import_id)
        if load is None or found is None or load.finished_at is not None:
            return
        query = (
            select(ImportRow.id, ImportRow.clean)
            .where(ImportRow.import_id == import_id, ImportRow.status.in_(LOADABLE))
            .order_by(ImportRow.row_number)
        )
        rows = [ContactRow(row_id, clean) for row_id, clean in (await session.execute(query))]
    with step("load", destination=load.destination, rows=len(rows)):
        result = await worker.connector(load, found).load(rows)
    await _save_load(worker, import_id, load.id, result)


async def _save_load(
    worker: Worker, import_id: uuid.UUID, load_id: uuid.UUID, result: LoadResult
) -> None:
    failed = result.count("failed")
    async with worker.sessions.begin() as session:
        await move_import(session, import_id, "partly_loaded" if failed else "loaded")
        load = await session.get_one(Load, load_id)
        load.status = "partly_loaded" if failed else "loaded"
        load.sent = len(result.rows)
        load.created, load.updated = result.count("created"), result.count("updated")
        load.failed = failed
        load.finished_at = datetime.now(UTC)
        await session.execute(delete(LoadError).where(LoadError.load_id == load_id))
        for status, failing in (("loaded", False), ("load_failed", True)):
            ids = [row.row_id for row in result.rows if (row.outcome == "failed") == failing]
            await session.execute(
                update(ImportRow).where(ImportRow.id.in_(ids)).values(status=status)
            )
        session.add_all(
            LoadError(
                load_id=load_id,
                row_id=row.row_id,
                code=row.code or "failed",
                message=row.message or "",
            )
            for row in result.rows
            if row.code
        )


async def purge_expired(context: JobContext, timestamp: int) -> None:
    """Removes customers' data on time, then workspaces nobody has used for a week."""
    await purge(context.additional_context["worker"], datetime.now(UTC))


async def purge(worker: Worker, now: datetime) -> None:
    async with worker.sessions() as session:
        expired = await imports_past(session, now)
    for import_id in expired:
        async with worker.sessions.begin() as session:
            if found := await move_import(session, import_id, "expired"):
                await clear_import(session, found)
        await worker.saver.adelete_thread(str(import_id))
    async with worker.sessions.begin() as session:
        unused = Workspace.last_seen_at < now - WORKSPACE_LIFE
        orphans = await session.scalars(
            select(Import.id).join(Workspace, Import.workspace_id == Workspace.id).where(unused)
        )
        leftover = [str(import_id) for import_id in orphans]
        await session.execute(delete(Workspace).where(unused))
        await session.execute(delete(UsageCounter).where(_is_old_counter(now)))
    for thread_id in leftover:
        await worker.saver.adelete_thread(thread_id)
    log.info("purged", imports=len(expired))


def _is_old_counter(now: datetime) -> Any:
    """Every window is a day at most, and an import's budget starts on the day it was made."""
    return UsageCounter.window_start < now - timedelta(days=2)


async def retry_stalled(context: JobContext, timestamp: int) -> None:
    await restart_stalled_jobs(context.app.job_manager)


async def restart_stalled_jobs(manager: JobManager) -> None:
    """Runs jobs again whose worker went away, for example in a restart."""
    for job in await manager.get_stalled_jobs(seconds_since_heartbeat=STALLED_SECONDS):
        log.warning("job_restarted", job=job.task_name)
        # In the past, because the database's clock can be a little behind this one
        await manager.retry_job(job, retry_at=datetime.now(UTC) - timedelta(minutes=1))


@asynccontextmanager
async def make_worker(
    settings: Settings,
    mapper: MapperModel | None = None,
    sandbox: Sandbox | None = None,
    hubspot: httpx.AsyncClient | None = None,
) -> AsyncIterator[Worker]:
    engine = make_engine(settings)
    if hubspot is None and settings.hubspot_enabled:
        hubspot = make_client(settings)
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        settings.database_url,
        connection_class=AsyncConnection[DictRow],
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        min_size=1,
        max_size=IMPORTS_AT_ONCE + 1,
        open=False,
    )
    if sandbox is None and settings.allow_python_ops:
        sandbox = SandboxClient(settings)
    async with pool:
        saver = AsyncPostgresSaver(pool)
        try:
            yield Worker(
                settings=settings,
                sessions=make_sessions(engine),
                mapper=mapper or make_mapper(settings, RECORDINGS),
                sandbox=sandbox if settings.allow_python_ops else None,
                saver=saver,
                graph=build_graph(saver),
                hubspot=hubspot,
            )
        finally:
            if hubspot:
                await hubspot.aclose()
            await engine.dispose()


async def run_worker(settings: Settings) -> None:
    jobs = make_jobs(settings)
    async with jobs.open_async():
        if not await jobs.check_connection_async():
            sys.exit("The job tables are missing. Run `make migrate` first.")
        async with make_worker(settings) as worker:
            log.info("worker_started", mode=settings.llm_mode)
            await jobs.run_worker_async(
                concurrency=IMPORTS_AT_ONCE,
                additional_context={"worker": worker},
                delete_jobs="successful",
            )


async def worker_is_alive(settings: Settings) -> bool:
    """Whether a worker has reported to the queue in the last minute."""
    recent = "SELECT now() - max(last_heartbeat) < interval '1 minute' FROM procrastinate_workers"
    async with await AsyncConnection.connect(settings.database_url, connect_timeout=5) as database:
        row = await (await database.execute(recent)).fetchone()
    return bool(row and row[0])


def main() -> None:
    """Started as `rowbridge-worker`. With `--check` it is the container's health check."""
    settings = get_settings()
    if sys.argv[1:] == ["--check"]:
        sys.exit(not asyncio.run(worker_is_alive(settings)))
    set_up_telemetry(settings, "worker")
    asyncio.run(run_worker(settings))

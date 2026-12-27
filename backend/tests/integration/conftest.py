"""One throwaway PostgreSQL for all integration tests, and the app and worker on top of it."""

import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from rowbridge.agent.model import MapperModel
from rowbridge.api.app import create_app
from rowbridge.jobs import Worker, make_jobs, make_worker, restart_stalled_jobs
from rowbridge.sandbox_client import Sandbox
from rowbridge.settings import Settings
from tests.conftest import TEST_VALUES, MakeSettings

BACKEND = Path(__file__).resolve().parents[2]


def migrate(database_url: str) -> None:
    # A fresh clone has no .env, so the settings have to come from here
    values = {name.upper(): value for name, value in TEST_VALUES.items()}
    env = {**os.environ, **values, "DATABASE_URL": database_url}
    for module in (["alembic", "upgrade", "head"], ["rowbridge.db.setup"]):
        subprocess.run([sys.executable, "-m", *module], cwd=BACKEND, env=env, check=True)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:18.7-trixie", driver=None) as container:
        url = container.get_connection_url().replace("postgres://", "postgresql://", 1)
        migrate(url)
        yield url


@pytest.fixture
async def clean_database(database_url: str) -> str:
    engine = create_async_engine(database_url.replace("postgresql://", "postgresql+psycopg://"))
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE workspaces, usage_counters, llm_calls, procrastinate_jobs, checkpoints, "
                "checkpoint_blobs, checkpoint_writes CASCADE"
            )
        )
    await engine.dispose()
    return database_url


@dataclass
class Visitor:
    """A browser with its own cookie, and the worker that does its jobs when told to."""

    client: AsyncClient
    work: Callable[[], Any]

    async def upload(self, data: bytes | str, name: str = "contacts.csv") -> Response:
        content = data.encode() if isinstance(data, str) else data
        return await self.client.post("/imports", files={"file": (name, content)})

    async def sample(self, name: str) -> dict[str, Any]:
        response = await self.client.post("/imports", json={"sample": name})
        assert response.status_code == 202, response.text
        return await self.after_work(response.json()["id"])

    async def after_work(self, import_id: str) -> dict[str, Any]:
        await self.work()
        return await self.get(import_id)

    async def get(self, import_id: str) -> dict[str, Any]:
        response = await self.client.get(f"/imports/{import_id}")
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    async def answer(self, view: dict[str, Any], **by_target: Any) -> dict[str, Any]:
        answers = [
            {"question_id": question["id"], "value": by_target[question["target"]]}
            for question in view["questions"]
        ]
        path = f"/imports/{view['id']}/answers"
        response = await self.client.post(path, json={"answers": answers})
        assert response.status_code == 202, response.text
        return await self.after_work(view["id"])

    async def load(
        self, import_id: str, destination: str = "postgres", token: str = ""
    ) -> dict[str, Any]:
        path = f"/imports/{import_id}/load"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        body = {"destination": destination}
        response = await self.client.post(path, json=body, headers=headers)
        assert response.status_code == 202, response.text
        return await self.after_work(import_id)

    async def rows(self, import_id: str, **params: Any) -> list[dict[str, Any]]:
        response = await self.client.get(f"/imports/{import_id}/rows", params=params)
        rows: list[dict[str, Any]] = response.json()["rows"]
        return rows


@dataclass
class System:
    settings: Settings
    app: Any
    worker: Worker
    work: Callable[[], Any]
    retry_stalled: Callable[[], Any]

    @asynccontextmanager
    async def visitor(self, **headers: str) -> AsyncIterator[Visitor]:
        transport = ASGITransport(self.app, raise_app_exceptions=False)
        base_url = "http://test/api/v1"
        async with AsyncClient(transport=transport, base_url=base_url, headers=headers) as client:
            yield Visitor(client, self.work)


type StartSystem = Callable[..., AbstractAsyncContextManager[System]]


@pytest.fixture
def start_system(clean_database: str, make_settings: MakeSettings) -> StartSystem:
    @asynccontextmanager
    async def start(
        mapper: MapperModel | None = None,
        sandbox: Sandbox | None = None,
        hubspot: AsyncClient | None = None,
        **changes: Any,
    ) -> AsyncIterator[System]:
        defaults = {"allow_python_ops": False, "imports_per_hour": 100}
        settings = make_settings(database_url=clean_database, **{**defaults, **changes})
        app = create_app(settings)
        jobs = make_jobs(settings)
        # They start on the minute, so with them a test's result could depend on the clock
        jobs.periodic_registry.periodic_tasks.clear()
        async with (
            app.router.lifespan_context(app),
            jobs.open_async(),
            make_worker(settings, mapper, sandbox, hubspot) as worker,
        ):

            async def work() -> None:
                """Runs every job that is waiting, then stops."""
                await jobs.run_worker_async(
                    wait=False,
                    install_signal_handlers=False,
                    additional_context={"worker": worker},
                )

            async def stalled() -> None:
                await restart_stalled_jobs(jobs.job_manager)

            yield System(settings, app, worker, work, stalled)

    return start


@pytest.fixture
async def system(start_system: StartSystem) -> AsyncIterator[System]:
    async with start_system() as running:
        yield running


@pytest.fixture
async def visitor(system: System) -> AsyncIterator[Visitor]:
    async with system.visitor() as client:
        yield client

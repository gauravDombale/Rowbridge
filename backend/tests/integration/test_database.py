import psycopg

from tests.integration.conftest import System, migrate


async def test_migrate_can_run_twice_and_the_api_is_ready(system: System) -> None:
    migrate(system.settings.database_url)

    with psycopg.connect(system.settings.database_url) as connection:
        rows = connection.execute(
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname IN ('public', 'dest')"
        )
        tables = {name for (name,) in rows}
    assert {"public.procrastinate_jobs", "public.checkpoints", "public.imports"} <= tables
    assert "dest.contacts" in tables

    async with system.visitor() as visitor:
        response = await visitor.client.get("/readyz")
    assert (response.status_code, response.json()) == (200, {"status": "ready", "database": "up"})

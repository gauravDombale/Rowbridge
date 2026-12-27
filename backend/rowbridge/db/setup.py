"""Creates the tables that Procrastinate and LangGraph own. Safe to run again.

`make migrate` runs this after Alembic, which handles Rowbridge's own tables.
"""

import asyncio

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from rowbridge.jobs import make_jobs
from rowbridge.settings import Settings, get_settings


async def set_up_library_tables(settings: Settings) -> None:
    jobs = make_jobs(settings)
    async with jobs.open_async():
        # Procrastinate's schema script fails when its tables already exist
        if not await jobs.check_connection_async():
            await jobs.schema_manager.apply_schema_async()

    async with AsyncPostgresSaver.from_conn_string(settings.database_url) as saver:
        await saver.setup()


if __name__ == "__main__":
    asyncio.run(set_up_library_tables(get_settings()))
    print("Database is ready.")

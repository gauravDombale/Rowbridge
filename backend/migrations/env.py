"""Alembic's entry point. The database address comes from Rowbridge's settings."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from rowbridge.db.tables import Base
from rowbridge.settings import get_settings

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

engine = create_engine(get_settings().sqlalchemy_url)
with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_schemas=True,
        # Leaves out the tables that LangGraph and Procrastinate own
        include_object=lambda _object, name, kind, _reflected, _compare: (
            kind != "table" or name in {table.name for table in Base.metadata.tables.values()}
        ),
    )
    with context.begin_transaction():
        context.run_migrations()

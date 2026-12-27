"""Reads and writes for imports and their rows. Every read by a visitor names a workspace."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from rowbridge.core.apply import CleanRow, mark_duplicates
from rowbridge.core.status import ImportStatus, check_move
from rowbridge.db.tables import Import, ImportRow, Question
from rowbridge.readers import Table

INSERT_BATCH = 500
LOADABLE = ("ready", "loaded", "load_failed")


async def move_import(
    session: AsyncSession, import_id: uuid.UUID, new: ImportStatus, error_code: str | None = None
) -> Import | None:
    """The one place where an import's status changes. Locks the import until the commit."""
    found = await session.get(Import, import_id, with_for_update=True, populate_existing=True)
    if found is None:
        return None
    check_move(cast("ImportStatus", found.status), new)
    found.status = new
    found.error_code = error_code
    return found


async def find_import(
    session: AsyncSession, workspace_id: uuid.UUID, import_id: uuid.UUID, *, lock: bool = False
) -> Import | None:
    query = select(Import).where(Import.id == import_id, Import.workspace_id == workspace_id)
    return await session.scalar(query.with_for_update() if lock else query)


async def replace_rows(
    session: AsyncSession, import_id: uuid.UUID, table: Table, results: Sequence[CleanRow]
) -> None:
    """Writes all rows of an import. Running it again gives the same rows, not twice as many."""
    await session.execute(delete(ImportRow).where(ImportRow.import_id == import_id))
    ids = [uuid.uuid7() for _ in results]
    values = [
        {
            "id": ids[i],
            "import_id": import_id,
            "row_number": table.row_numbers[i],
            "source": table.rows[i],
            "clean": result.clean,
            "status": result.status,
            "errors": result.errors,
            "duplicate_of": None if result.duplicate_of is None else ids[result.duplicate_of],
        }
        for i, result in enumerate(results)
    ]
    for start in range(0, len(values), INSERT_BATCH):
        await session.execute(insert(ImportRow), values[start : start + INSERT_BATCH])


async def recheck_duplicates(session: AsyncSession, import_id: uuid.UUID) -> None:
    """After an edit, an email can start or stop repeating another row's."""
    query = select(ImportRow).where(ImportRow.import_id == import_id).order_by(ImportRow.row_number)
    rows = list(await session.scalars(query))
    results = [CleanRow(row.clean, row.errors) for row in rows]
    mark_duplicates(results)
    for row, result in zip(rows, results, strict=True):
        target = None if result.duplicate_of is None else rows[result.duplicate_of].id
        if target is not None:
            row.status, row.duplicate_of = "duplicate", target
        elif row.status == "duplicate":
            row.status, row.duplicate_of = "needs_fix" if row.errors else "ready", None


async def count_rows(session: AsyncSession, import_id: uuid.UUID) -> dict[str, int]:
    query = (
        select(ImportRow.status, func.count())
        .where(ImportRow.import_id == import_id)
        .group_by(ImportRow.status)
    )
    return {status: count for status, count in (await session.execute(query))}


async def clear_import(session: AsyncSession, expired: Import) -> None:
    """Removes everything that came from the customer's file."""
    await session.execute(delete(ImportRow).where(ImportRow.import_id == expired.id))
    await session.execute(delete(Question).where(Question.import_id == expired.id))
    expired.file_bytes = None
    expired.profile = None
    expired.warnings = []
    expired.file_name = "expired"


async def imports_past(session: AsyncSession, now: datetime) -> list[uuid.UUID]:
    query = select(Import.id).where(Import.expires_at <= now, Import.status != "expired")
    return list(await session.scalars(query))


async def forget_agent_state(session: AsyncSession, import_id: uuid.UUID) -> None:
    """Deletes what LangGraph saved for an import, in the caller's transaction."""
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        statement = text(f"DELETE FROM {table} WHERE thread_id = :id")
        await session.execute(statement, {"id": str(import_id)})

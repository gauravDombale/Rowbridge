"""Loads contacts into `dest.contacts`, each workspace into its own part."""

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import literal_column
from sqlalchemy.dialects.postgresql import insert

from rowbridge.connectors.base import BATCH_SIZE, ContactRow, LoadResult, RowResult
from rowbridge.db.engine import Sessions
from rowbridge.db.tables import DestContact, utc_now


class PostgresConnector:
    def __init__(self, sessions: Sessions, workspace_id: uuid.UUID, import_id: uuid.UUID) -> None:
        self.sessions = sessions
        self.workspace_id = workspace_id
        self.import_id = import_id

    async def load(self, rows: Sequence[ContactRow]) -> LoadResult:
        result = LoadResult()
        for start in range(0, len(rows), BATCH_SIZE):
            result.rows += await self._load_batch(rows[start : start + BATCH_SIZE])
        return result

    async def _load_batch(self, rows: Sequence[ContactRow]) -> list[RowResult]:
        new = insert(DestContact).values([self._record(row.values) for row in rows])
        kept = {"workspace_id", "email"}
        changes = {c.name: c for c in new.excluded if c.name not in kept}
        statement: Any = new.on_conflict_do_update(
            index_elements=[DestContact.workspace_id, DestContact.email],
            set_=changes,
            # xmax is zero only on a row version that an insert made
        ).returning(DestContact.email, literal_column("(xmax = 0)"))
        async with self.sessions.begin() as session:
            inserted: dict[str, bool] = {
                email: is_new for email, is_new in await session.execute(statement)
            }
        return [
            RowResult(row.row_id, "created" if inserted[row.values["email"] or ""] else "updated")
            for row in rows
        ]

    def _record(self, values: dict[str, str | None]) -> dict[str, Any]:
        signup, amount = values["signup_date"], values["contract_value"]
        return {
            **values,
            "signup_date": date.fromisoformat(signup) if signup else None,
            "contract_value": Decimal(amount) if amount else None,
            "workspace_id": self.workspace_id,
            "last_import_id": self.import_id,
            "updated_at": utc_now(),
        }

"""The agent's storage in PostgreSQL. Each method is one transaction."""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from rowbridge.agent.model import Usage
from rowbridge.agent.prompts import PROMPT_VERSION
from rowbridge.agent.store import ImportGone, SavedRecipe
from rowbridge.core import policy
from rowbridge.core.apply import CleanRow
from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import FieldMapping, Recipe, fingerprint
from rowbridge.core.schema import CONTACT
from rowbridge.core.status import ImportStatus, WrongMove
from rowbridge.db import tables
from rowbridge.db.engine import Sessions
from rowbridge.db.imports import move_import, replace_rows
from rowbridge.db.usage import DAY, add_within, give_back, window_start
from rowbridge.readers import Table, read_table
from rowbridge.settings import Settings

# Budgets are counted in millionths of a dollar
MICRO = Decimal(1_000_000)


class PostgresStore:
    def __init__(self, sessions: Sessions, settings: Settings, import_id: uuid.UUID) -> None:
        self.sessions = sessions
        self.settings = settings
        self.import_id = import_id
        self._table: Table | None = None
        self._profile: FileProfile | None = None

    async def _import(self, session: AsyncSession, *, with_file: bool = False) -> tables.Import:
        options = [undefer(tables.Import.file_bytes)] if with_file else []
        found = await session.get(tables.Import, self.import_id, options=options)
        if found is None or found.status == "expired":
            raise ImportGone
        return found

    async def status(self) -> ImportStatus:
        async with self.sessions() as session:
            return cast("ImportStatus", (await self._import(session)).status)

    async def table(self) -> Table:
        if self._table is None:
            async with self.sessions() as session:
                data = (await self._import(session, with_file=True)).file_bytes
            if data is None:
                raise ImportGone
            self._table = await asyncio.to_thread(read_table, data, self.settings.file_limits)
        return self._table

    async def profile(self) -> FileProfile:
        if self._profile is None:
            async with self.sessions() as session:
                self._profile = FileProfile.model_validate((await self._import(session)).profile)
        return self._profile

    async def save_profile(self, profile: FileProfile) -> None:
        self._profile = profile
        async with self.sessions.begin() as session:
            (await self._import(session)).profile = profile.model_dump()

    async def set_status(self, status: ImportStatus) -> None:
        async with self.sessions.begin() as session:
            await self._move(session, status)

    async def _move(self, session: AsyncSession, status: ImportStatus) -> tables.Import:
        try:
            found = await move_import(session, self.import_id, status)
        except WrongMove as problem:
            raise ImportGone from problem
        if found is None:
            raise ImportGone
        return found

    async def find_recipe(self) -> SavedRecipe | None:
        names = (await self.profile()).names
        async with self.sessions() as session:
            found = await self._newest_recipe(session, await self._import(session), names)
        if found is None:
            return None
        mappings = [FieldMapping.model_validate(mapping) for mapping in found.mappings]
        return SavedRecipe(mappings, found.baseline_errors)

    async def _newest_recipe(
        self, session: AsyncSession, current: tables.Import, columns: Sequence[str]
    ) -> tables.Recipe | None:
        query = (
            select(tables.Recipe)
            .where(
                tables.Recipe.workspace_id == current.workspace_id,
                tables.Recipe.fingerprint == fingerprint(columns),
            )
            .order_by(tables.Recipe.version.desc())
            .limit(1)
        )
        return await session.scalar(query)

    async def save_mappings(
        self, recipe: Recipe, warnings: Sequence[dict[str, Any]], *, reused: bool
    ) -> None:
        file_warnings = self._file_warnings(await self.table())
        async with self.sessions.begin() as session:
            current = await self._import(session)
            current.mappings = [mapping.model_dump() for mapping in recipe.fields]
            current.reused_recipe = reused
            current.warnings = [*file_warnings, *warnings]

    @staticmethod
    def _file_warnings(table: Table) -> list[dict[str, Any]]:
        if table.guessed_encoding is None:
            return []
        message = (
            f"The file does not say how its text is encoded. It was read as "
            f"{table.guessed_encoding}, so check names with accents."
        )
        return [{"target": None, "message": message}]

    async def ask(self, round_number: int, questions: Sequence[policy.Question]) -> list[str]:
        async with self.sessions.begin() as session:
            # Left over when this step was cut off and runs again
            open_ones = delete(tables.Question).where(
                tables.Question.import_id == self.import_id, tables.Question.answered_at.is_(None)
            )
            await session.execute(open_ones)
            rows = [
                tables.Question(
                    id=uuid.uuid7(),
                    import_id=self.import_id,
                    round=round_number,
                    kind=question.kind,
                    target=question.target,
                    payload=question.payload,
                )
                for question in questions
            ]
            session.add_all(rows)
            await self._move(session, "waiting")
        return [str(row.id) for row in rows]

    async def answers(self) -> dict[str, policy.Answer]:
        query = select(tables.Question).where(
            tables.Question.import_id == self.import_id, tables.Question.answered_at.is_not(None)
        )
        async with self.sessions() as session:
            rows = await session.scalars(query)
            return {str(row.id): row.answer["value"] for row in rows if row.answer}

    async def finish(
        self, recipe: Recipe, results: Sequence[CleanRow], error_rates: Mapping[str, float]
    ) -> None:
        table = await self.table()
        mappings = [mapping.model_dump() for mapping in recipe.fields]
        async with self.sessions.begin() as session:
            # Locks the import first, so a delete or an expiry waits or wins, never half of each
            current = await self._move(session, "ready")
            await replace_rows(session, self.import_id, table, results)
            newest = await self._newest_recipe(session, current, table.headers)
            if newest is None or newest.mappings != mappings:
                newest = tables.Recipe(
                    id=uuid.uuid7(),
                    workspace_id=current.workspace_id,
                    fingerprint=fingerprint(table.headers),
                    version=newest.version + 1 if newest else 1,
                    schema_version=CONTACT.version,
                    mappings=mappings,
                    baseline_errors=dict(error_rates),
                )
                session.add(newest)
                await session.flush()
            current.recipe_id = newest.id
            current.mappings = mappings

    def _budgets(self) -> list[tuple[str, datetime, int]]:
        today = window_start(datetime.now(UTC), DAY)
        # A UUIDv7 holds the time it was made, in milliseconds
        import_day = window_start(datetime.fromtimestamp(self.import_id.time / 1000, UTC), DAY)
        return [
            ("llm:day", today, int(self.settings.daily_llm_budget_usd * MICRO)),
            (
                f"llm:import:{self.import_id}",
                import_day,
                int(self.settings.import_llm_budget_usd * MICRO),
            ),
        ]

    async def reserve(self, amount: Decimal) -> bool:
        micros = _micros(amount)
        async with self.sessions() as session:
            for key, window, limit in self._budgets():
                if not await add_within(session, key, window, micros, limit):
                    await session.rollback()
                    return False
            await session.commit()
        return True

    async def settle(self, reserved: Decimal, spent: Decimal) -> None:
        unused = _micros(reserved) - _micros(spent)
        async with self.sessions.begin() as session:
            for key, window, _ in self._budgets():
                await give_back(session, key, window, unused)

    async def record_call(self, purpose: str, usage: Usage, outcome: str) -> None:
        async with self.sessions.begin() as session:
            exists = await session.scalar(
                select(func.count()).where(tables.Import.id == self.import_id)
            )
            session.add(
                tables.LlmCall(
                    import_id=self.import_id if exists else None,
                    purpose=purpose,
                    model=usage.model,
                    prompt_version=PROMPT_VERSION,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost_usd=usage.cost,
                    latency_ms=usage.milliseconds,
                    outcome=outcome,
                )
            )


def _micros(amount: Decimal) -> int:
    return int((amount * MICRO).to_integral_value(rounding="ROUND_CEILING"))

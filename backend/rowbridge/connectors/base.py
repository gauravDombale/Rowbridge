"""What every destination has to do."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

BATCH_SIZE = 500

type Outcome = Literal["created", "updated", "failed"]


@dataclass(frozen=True)
class ContactRow:
    row_id: uuid.UUID
    values: dict[str, str | None]


@dataclass(frozen=True)
class RowResult:
    row_id: uuid.UUID
    outcome: Outcome
    code: str | None = None
    message: str | None = None
    """Why it failed. On a row that went through, a warning."""


@dataclass
class LoadResult:
    rows: list[RowResult] = field(default_factory=list)

    def count(self, outcome: str) -> int:
        return sum(row.outcome == outcome for row in self.rows)


class Connector(Protocol):
    async def load(self, rows: Sequence[ContactRow]) -> LoadResult:
        """Upserts rows by email, and reports on every one. Safe to run again."""
        ...

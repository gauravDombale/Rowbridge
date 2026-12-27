"""Rowbridge's own tables. LangGraph and Procrastinate create theirs in `setup.py`."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

type Json = dict[str, Any]


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012
        datetime: DateTime(timezone=True),
        Json: JSONB,
        list[Json]: JSONB,
        dict[str, float]: JSONB,
        dict[str, str]: JSONB,
        dict[str, str | None]: JSONB,
        Decimal: Numeric(12, 6),
    }


def _parent(target: str, on_delete: str = "CASCADE") -> Any:
    return mapped_column(ForeignKey(target, ondelete=on_delete), index=True)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(default=utc_now)


class Recipe(Base):
    __tablename__ = "recipes"
    __table_args__ = (UniqueConstraint("workspace_id", "fingerprint", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    workspace_id: Mapped[uuid.UUID] = _parent("workspaces.id")
    fingerprint: Mapped[str]
    version: Mapped[int]
    schema_version: Mapped[str]
    mappings: Mapped[list[Json]]
    baseline_errors: Mapped[dict[str, float]]
    """Share of values that failed for each field when the recipe was accepted."""
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class Import(Base):
    __tablename__ = "imports"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    workspace_id: Mapped[uuid.UUID] = _parent("workspaces.id")
    file_name: Mapped[str]
    file_kind: Mapped[str]
    file_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    size_bytes: Mapped[int]
    row_count: Mapped[int]
    skipped_rows: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(default="queued")
    error_code: Mapped[str | None]
    profile: Mapped[Json | None]
    mappings: Mapped[list[Json] | None]
    """The mapping in use, before and after it is saved as a recipe."""
    warnings: Mapped[list[Json]] = mapped_column(default=list)
    recipe_id: Mapped[uuid.UUID | None] = _parent("recipes.id", "SET NULL")
    reused_recipe: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(index=True)


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    import_id: Mapped[uuid.UUID] = _parent("imports.id")
    round: Mapped[int]
    kind: Mapped[str]
    target: Mapped[str]
    payload: Mapped[Json]
    answer: Mapped[Json | None]
    answered_at: Mapped[datetime | None]


class ImportRow(Base):
    __tablename__ = "import_rows"
    __table_args__ = (
        UniqueConstraint("import_id", "row_number"),
        Index("ix_import_rows_import_status", "import_id", "status", "row_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    import_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("imports.id", ondelete="CASCADE"))
    row_number: Mapped[int]
    source: Mapped[dict[str, str]]
    clean: Mapped[dict[str, str | None]]
    status: Mapped[str]
    errors: Mapped[dict[str, str]]
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        # Checked at commit, because a file's rows are written together
        ForeignKey("import_rows.id", ondelete="SET NULL", deferrable=True, initially="DEFERRED")
    )


class Load(Base):
    __tablename__ = "loads"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    import_id: Mapped[uuid.UUID] = _parent("imports.id")
    destination: Mapped[str]
    status: Mapped[str] = mapped_column(default="queued")
    sent: Mapped[int] = mapped_column(default=0)
    created: Mapped[int] = mapped_column(default=0)
    updated: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    started_at: Mapped[datetime] = mapped_column(default=utc_now)
    finished_at: Mapped[datetime | None]


class LoadError(Base):
    __tablename__ = "load_errors"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    load_id: Mapped[uuid.UUID] = _parent("loads.id")
    row_id: Mapped[uuid.UUID | None] = _parent("import_rows.id")
    code: Mapped[str]
    message: Mapped[str]


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    import_id: Mapped[uuid.UUID | None] = _parent("imports.id", "SET NULL")
    purpose: Mapped[str]
    model: Mapped[str]
    prompt_version: Mapped[str]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[Decimal]
    latency_ms: Mapped[int]
    outcome: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utc_now, index=True)


class UsageCounter(Base):
    __tablename__ = "usage_counters"

    key: Mapped[str] = mapped_column(primary_key=True)
    window_start: Mapped[datetime] = mapped_column(primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger)
    """Imports for rate limits, millionths of a dollar for budgets."""


class DestContact(Base):
    """The built-in destination that everyone can load into."""

    __tablename__ = "contacts"
    __table_args__ = {"schema": "dest"}  # noqa: RUF012

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    email: Mapped[str] = mapped_column(primary_key=True)
    first_name: Mapped[str]
    last_name: Mapped[str | None]
    phone: Mapped[str | None]
    company: Mapped[str | None]
    job_title: Mapped[str | None]
    lifecycle_stage: Mapped[str | None]
    country: Mapped[str | None]
    signup_date: Mapped[date | None]
    contract_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    last_import_id: Mapped[uuid.UUID]
    updated_at: Mapped[datetime] = mapped_column(default=utc_now)

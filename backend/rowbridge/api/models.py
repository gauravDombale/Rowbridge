"""The API's JSON shapes. The web app's types are generated from these."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import FieldMapping
from rowbridge.core.status import ImportStatus

type Sample = Literal["messy_crm", "messy_crm_next_month", "events_export"]
type RowState = Literal["ready", "needs_fix", "duplicate", "loaded", "load_failed"]
type Destination = Literal["postgres", "hubspot"]


class SampleRequest(BaseModel):
    sample: Sample


class Example(BaseModel):
    before: str
    after: str | None


class MappingView(FieldMapping):
    label: str
    required: bool
    source_columns: list[str]
    change: str
    """What the operation does, in words."""
    examples: list[Example]


class Warning(BaseModel):
    target: str | None
    message: str


class Option(BaseModel):
    value: str
    label: str
    samples: list[str] = []


class QuestionView(BaseModel):
    id: uuid.UUID
    kind: str
    target: str
    target_label: str
    text: str
    detail: str | None
    options: list[Option]
    preselected: str | None
    samples: list[str]
    values: list[str]
    """Set for `value_meaning`: the values that need a meaning. Answer with one for each."""
    code: str | None
    examples: list[Example]


class Cost(BaseModel):
    calls: int
    input_tokens: int
    output_tokens: int
    usd: float


class LoadView(BaseModel):
    destination: Destination
    status: str
    sent: int
    created: int
    updated: int
    failed: int


class ErrorInfo(BaseModel):
    code: str
    message: str


class ImportView(BaseModel):
    id: uuid.UUID
    file_name: str
    file_kind: str
    size_bytes: int
    row_count: int
    skipped_rows: int
    status: ImportStatus
    error: ErrorInfo | None
    created_at: datetime
    expires_at: datetime
    reused_recipe: bool
    uses_ai: bool
    """False when this server runs without a model, on saved answers and name matching."""
    hubspot_enabled: bool
    counts: dict[str, int]
    profile: FileProfile | None
    mappings: list[MappingView]
    warnings: list[Warning]
    questions: list[QuestionView]
    cost: Cost
    last_load: LoadView | None


class AnswerIn(BaseModel):
    question_id: uuid.UUID
    value: str | dict[str, str | None]


class AnswersIn(BaseModel):
    answers: Annotated[list[AnswerIn], Field(min_length=1, max_length=10)]


class ColumnChoice(BaseModel):
    """Another column for one field, or none. The server picks how to read it."""

    model_config = ConfigDict(extra="forbid")

    target: str
    column: str | None


class MappingsIn(BaseModel):
    mappings: Annotated[list[ColumnChoice | FieldMapping], Field(min_length=1, max_length=20)]


class RowEdit(BaseModel):
    clean: dict[str, Annotated[str, StringConstraints(max_length=1000)] | None]


class RowView(BaseModel):
    id: uuid.UUID
    row_number: int
    status: RowState
    source: dict[str, str]
    clean: dict[str, str | None]
    errors: dict[str, str]
    """What is wrong, in words, by field."""
    duplicate_of_row: int | None
    load_note: str | None
    """Why the destination refused the row, or a warning about a row that it took."""


class RowsPage(BaseModel):
    rows: list[RowView]
    next_cursor: int | None


class LoadRequest(BaseModel):
    destination: Destination


class ResultsView(BaseModel):
    available: bool
    results: dict[str, Any] | None


class DayStats(BaseModel):
    day: str
    imports: int
    failed_imports: int
    calls: int
    failed_calls: int
    cost_usd: float
    median_latency_ms: float | None


class StatsView(BaseModel):
    days: list[DayStats]

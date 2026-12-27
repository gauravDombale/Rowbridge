"""Turns database rows into the API's JSON shapes."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from rowbridge.api.errors import DEFAULT_MESSAGES
from rowbridge.api.models import (
    Cost,
    ErrorInfo,
    Example,
    ImportView,
    LoadView,
    MappingView,
    QuestionView,
    Warning,
)
from rowbridge.core.describe import describe_op
from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import FieldMapping
from rowbridge.core.schema import CONTACT, is_blank
from rowbridge.db.imports import count_rows
from rowbridge.db.tables import Import, ImportRow, LlmCall, Load, Question
from rowbridge.settings import Settings

EXAMPLE_ROWS = 50
EXAMPLES = 3


async def import_view(session: AsyncSession, found: Import, settings: Settings) -> ImportView:
    rows = await session.scalars(
        select(ImportRow)
        .where(ImportRow.import_id == found.id)
        .order_by(ImportRow.row_number)
        .limit(EXAMPLE_ROWS)
    )
    questions = await session.scalars(
        select(Question)
        .where(Question.import_id == found.id, Question.answered_at.is_(None))
        .order_by(Question.id)
    )
    last_load = await session.scalar(
        select(Load).where(Load.import_id == found.id).order_by(Load.id.desc()).limit(1)
    )
    totals = select(
        func.count(),
        func.coalesce(func.sum(LlmCall.input_tokens), 0),
        func.coalesce(func.sum(LlmCall.output_tokens), 0),
        func.coalesce(func.sum(LlmCall.cost_usd), 0),
    ).where(LlmCall.import_id == found.id)
    calls, tokens_in, tokens_out, usd = (await session.execute(totals)).one()

    return ImportView(
        id=found.id,
        file_name=found.file_name,
        file_kind=found.file_kind,
        size_bytes=found.size_bytes,
        row_count=found.row_count,
        skipped_rows=found.skipped_rows,
        status=found.status,
        error=ErrorInfo(code=found.error_code, message=DEFAULT_MESSAGES[found.error_code])
        if found.error_code
        else None,
        created_at=found.created_at,
        expires_at=found.expires_at,
        reused_recipe=found.reused_recipe,
        uses_ai=settings.llm_mode != "fake",
        hubspot_enabled=settings.hubspot_enabled,
        counts=await count_rows(session, found.id),
        profile=FileProfile.model_validate(found.profile) if found.profile else None,
        mappings=mapping_views(found.mappings or [], list(rows)),
        warnings=[Warning.model_validate(warning) for warning in found.warnings],
        questions=[question_view(question) for question in questions],
        cost=Cost(calls=calls, input_tokens=tokens_in, output_tokens=tokens_out, usd=float(usd)),
        last_load=LoadView.model_validate(last_load, from_attributes=True) if last_load else None,
    )


def mapping_views(
    mappings: Sequence[dict[str, Any]], rows: Sequence[ImportRow]
) -> list[MappingView]:
    views = []
    for data in mappings:
        mapping = FieldMapping.model_validate(data)
        field = CONTACT.field(mapping.target)
        views.append(
            MappingView(
                **mapping.model_dump(),
                label=field.label,
                required=field.required,
                source_columns=mapping.sources,
                change=describe_op(mapping.op),
                examples=_examples(mapping, rows),
            )
        )
    return views


def _examples(mapping: FieldMapping, rows: Sequence[ImportRow]) -> list[Example]:
    """Before and after, from the first rows that have a value. Different values only."""
    found: dict[str, Example] = {}
    for row in rows:
        cells = [cell for source in mapping.sources if not is_blank(cell := row.source[source])]
        before = " | ".join(cells)
        if before and before not in found:
            found[before] = Example(before=before, after=row.clean[mapping.target])
        if len(found) == EXAMPLES:
            break
    return list(found.values())


def question_view(question: Question) -> QuestionView:
    return QuestionView(
        id=question.id,
        kind=question.kind,
        target=question.target,
        target_label=CONTACT.field(question.target).label,
        **question.payload,
    )

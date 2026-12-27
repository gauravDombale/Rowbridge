"""Everything under `/imports`."""

import asyncio
import csv
import hashlib
import hmac
import io
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import aliased
from starlette.datastructures import UploadFile

from rowbridge.api.context import (
    AppContext,
    Context,
    ImportToChange,
    MaybeWorkspace,
    OwnImport,
    Session,
    is_owner,
    write_cookie,
)
from rowbridge.api.errors import ApiError, ErrorBody
from rowbridge.api.models import (
    AnswersIn,
    ColumnChoice,
    ImportView,
    LoadRequest,
    MappingsIn,
    RowEdit,
    RowsPage,
    RowState,
    RowView,
    SampleRequest,
)
from rowbridge.api.views import import_view
from rowbridge.core.describe import describe_error
from rowbridge.core.policy import LEAVE_BLANK, InvalidAnswer, apply_answer, check_answer
from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import FieldMapping, PythonCode, Recipe, make_recipe
from rowbridge.core.schema import CONTACT
from rowbridge.core.validate import check_row
from rowbridge.db.imports import (
    LOADABLE,
    forget_agent_state,
    move_import,
    recheck_duplicates,
)
from rowbridge.db.tables import Import, ImportRow, Load, LoadError, Question, Workspace, utc_now
from rowbridge.db.usage import DAY, HOUR, add_within, window_start
from rowbridge.jobs import defer
from rowbridge.readers import Table, read_table
from rowbridge.settings import SAMPLES
from rowbridge.telemetry import log

router = APIRouter(prefix="/imports", tags=["imports"], responses={"4XX": {"model": ErrorBody}})

SAMPLE_FILES = {
    "messy_crm": "messy_crm.csv",
    "messy_crm_next_month": "messy_crm_next_month.csv",
    "events_export": "events_export.xlsx",
}
CHANGEABLE = {"ready", "loaded", "partly_loaded"}

UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            },
            "application/json": {"schema": {"$ref": "#/components/schemas/SampleRequest"}},
        },
    }
}


@router.post("", status_code=202, operation_id="createImport", openapi_extra=UPLOAD_BODY)
async def create_import(
    request: Request,
    response: Response,
    context: Context,
    session: Session,
    workspace: MaybeWorkspace,
) -> ImportView:
    """Takes a file, or the name of a sample, and queues it."""
    settings = context.settings
    if workspace is None:
        workspace = Workspace()
        session.add(workspace)
        await session.flush()
    write_cookie(settings, response, workspace.id)
    await _count_against_limits(request, context, workspace)

    file_name, data = await _read_upload(request)
    # Read here as well as in the job, so a file that cannot work is refused at once
    table: Table = await asyncio.to_thread(read_table, data, settings.file_limits)
    new = Import(
        workspace_id=workspace.id,
        file_name=file_name,
        file_kind=table.kind,
        file_bytes=data,
        size_bytes=len(data),
        row_count=len(table.rows),
        skipped_rows=table.skipped_rows,
        expires_at=utc_now() + timedelta(hours=settings.retention_hours),
    )
    session.add(new)
    await session.flush()
    await defer(context.jobs, session, "run_import", new.id)
    log.info("import_created", import_id=str(new.id), kind=table.kind, rows=len(table.rows))
    return await import_view(session, new, settings)


def _network(address: str) -> str:
    """One visitor often has a whole /64 of IPv6 addresses, so those count as one."""
    try:
        parsed = ip_address(address)
    except ValueError:
        return address
    return str(ip_network((parsed, 64), strict=False)) if parsed.version == 6 else address


async def _count_against_limits(
    request: Request, context: AppContext, workspace: Workspace
) -> None:
    """Counts first, in a transaction of its own, so files that are refused count as well."""
    settings, now = context.settings, datetime.now(UTC)
    address = _network(request.client.host) if request.client else "unknown"
    salt = settings.ip_hash_salt.get_secret_value().encode()
    address_hash = hmac.new(salt, address.encode(), hashlib.sha256).hexdigest()
    limits = [
        (f"imports:workspace:{workspace.id}", HOUR, settings.imports_per_hour),
        (f"imports:address:{address_hash}", DAY, settings.imports_per_day_per_ip),
    ]
    for key, length, limit in limits:
        window = window_start(now, length)
        async with context.sessions.begin() as counting:
            allowed = await add_within(counting, key, window, 1, limit)
        if not allowed:
            seconds = int((window + length - now).total_seconds()) + 1
            raise ApiError("rate_limited", headers={"Retry-After": str(seconds)})


async def _read_upload(request: Request) -> tuple[str, bytes]:
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        try:
            sample = SampleRequest.model_validate_json(await request.body()).sample
        except ValidationError as problem:
            raise ApiError("invalid_answer", "There is no such sample.") from problem
        path = SAMPLES / SAMPLE_FILES[sample]
        return path.name, await asyncio.to_thread(path.read_bytes)
    if content_type.startswith("multipart/form-data"):
        async with request.form(max_files=1, max_fields=1) as form:
            upload = form.get("file")
            if isinstance(upload, UploadFile):
                return _safe_name(upload.filename), await upload.read()
    raise ApiError("invalid_answer", "Send a file, or the name of a sample.")


def _safe_name(name: str | None) -> str:
    last_part = PurePosixPath((name or "").replace("\\", "/")).name
    printable = "".join(c for c in last_part if c.isprintable()).strip()
    return printable[:120] or "upload"


@router.get("/{import_id}", operation_id="getImport")
async def get_import(found: OwnImport, session: Session, context: Context) -> ImportView:
    return await import_view(session, found, context.settings)


@router.post("/{import_id}/answers", status_code=202, operation_id="answerQuestions")
async def answer_questions(
    found: ImportToChange, body: AnswersIn, session: Session, context: Context
) -> ImportView:
    """Takes the answers to all open questions at once, then carries on."""
    if found.status != "waiting":
        raise ApiError("wrong_state")
    query = select(Question).where(Question.import_id == found.id, Question.answered_at.is_(None))
    open_questions = {question.id: question for question in await session.scalars(query)}
    answers = {answer.question_id: answer.value for answer in body.answers}
    if set(answers) != set(open_questions) or len(answers) != len(body.answers):
        raise ApiError("invalid_answer", "Answer every open question once.")
    for question_id, value in answers.items():
        question = open_questions[question_id]
        try:
            check_answer(question.kind, question.target, question.payload, value)
        except InvalidAnswer as problem:
            raise ApiError("invalid_answer", str(problem)) from problem
        question.answer = {"value": value}
        question.answered_at = utc_now()
    await move_import(session, found.id, "mapping")
    await defer(context.jobs, session, "resume_import", found.id)
    await session.flush()
    return await import_view(session, found, context.settings)


@router.put("/{import_id}/mappings", status_code=202, operation_id="updateMappings")
async def update_mappings(
    found: ImportToChange, body: MappingsIn, session: Session, context: Context
) -> ImportView:
    """Takes a person's edits to the mapping and runs the recipe again."""
    if found.status not in {"ready", "needs_mapping"} or not found.profile or not found.mappings:
        raise ApiError("wrong_state")
    current = Recipe.model_construct(
        fields=[FieldMapping.model_validate(mapping) for mapping in found.mappings]
    )
    before = {mapping.target: mapping for mapping in current.fields}
    # A person's choice is settled, so later files with these columns bring no doubt about it
    settled = {"confidence": "high", "alternatives": []}
    profile = FileProfile.model_validate(found.profile)
    edited: dict[str, FieldMapping] = {}
    for change in body.mappings:
        if isinstance(change, ColumnChoice):
            edited[change.target] = _chosen(change, profile, current)
        elif change != before.get(change.target):
            edited[change.target] = change.model_copy(update=settled)
    code_before = {m.target: m.op for m in current.fields if isinstance(m.op, PythonCode)}
    for target, mapping in edited.items():
        if isinstance(mapping.op, PythonCode) and code_before.get(target) != mapping.op:
            raise ApiError("invalid_answer", "Generated code cannot be written or changed here.")
    # A warning about a field ends once a person has decided on it
    found.warnings = [warning for warning in found.warnings if warning["target"] not in edited]
    try:
        merged = [edited.pop(mapping.target, mapping) for mapping in current.fields]
        recipe = make_recipe([*merged, *edited.values()], profile.names)
    except ValidationError as problem:
        message = problem.errors(include_url=False)[0]["msg"].removeprefix("Value error, ")
        raise ApiError("invalid_answer", message) from problem
    if missing := [
        f.label for f in CONTACT.fields if f.required and not recipe.get(f.name).sources
    ]:
        raise ApiError("invalid_answer", f"{missing[0]} needs a column.")
    found.mappings = [mapping.model_dump() for mapping in recipe.fields]
    await move_import(session, found.id, "applying")
    await defer(context.jobs, session, "run_import", found.id)
    await session.flush()
    return await import_view(session, found, context.settings)


def _chosen(change: ColumnChoice, profile: FileProfile, current: Recipe) -> FieldMapping:
    if change.target not in CONTACT.names:
        raise ApiError("invalid_answer", "There is no such field.")
    if change.column is not None and change.column not in profile.names:
        raise ApiError("invalid_answer", "There is no such column.")
    value = LEAVE_BLANK if change.column is None else f"column:{change.column}"
    return apply_answer(current, profile, "choose_column", change.target, value).get(change.target)


@router.get("/{import_id}/rows", operation_id="listRows")
async def list_rows(
    found: OwnImport,
    session: Session,
    status: Annotated[list[RowState] | None, Query()] = None,
    cursor: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> RowsPage:
    query = (
        select(ImportRow)
        .where(ImportRow.import_id == found.id, ImportRow.row_number > cursor)
        .order_by(ImportRow.row_number)
        .limit(limit + 1)
    )
    if status:
        query = query.where(ImportRow.status.in_(status))
    rows = list(await session.scalars(query))
    page = await _row_views(session, found.id, rows[:limit])
    return RowsPage(rows=page, next_cursor=page[-1].row_number if len(rows) > limit else None)


async def _row_views(
    session: Session, import_id: uuid.UUID, rows: Iterable[ImportRow]
) -> list[RowView]:
    rows = list(rows)
    originals = {row.duplicate_of for row in rows if row.duplicate_of}
    first = aliased(ImportRow)
    numbers = dict(
        (
            await session.execute(select(first.id, first.row_number).where(first.id.in_(originals)))
        ).all()
    )
    last_load = select(Load.id).where(Load.import_id == import_id).order_by(Load.id.desc()).limit(1)
    sent = [row.id for row in rows if row.status in {"load_failed", "loaded"}]
    problems = dict(
        (
            await session.execute(
                select(LoadError.row_id, LoadError.message).where(
                    LoadError.load_id == last_load.scalar_subquery(), LoadError.row_id.in_(sent)
                )
            )
        ).all()
    )
    return [
        RowView(
            id=row.id,
            row_number=row.row_number,
            status=row.status,
            source=row.source,
            clean=row.clean,
            errors={name: describe_error(code) for name, code in row.errors.items()},
            duplicate_of_row=numbers.get(row.duplicate_of) if row.duplicate_of else None,
            load_note=problems.get(row.id),
        )
        for row in rows
    ]


@router.patch("/{import_id}/rows/{row_id}", operation_id="editRow")
async def edit_row(
    found: ImportToChange, row_id: uuid.UUID, body: RowEdit, session: Session
) -> RowView:
    """Changes clean values and checks the row again."""
    row = await session.get(ImportRow, row_id)
    if row is None or row.import_id != found.id:
        raise ApiError("not_found")
    if found.status not in CHANGEABLE:
        raise ApiError("wrong_state")
    if unknown := set(body.clean) - set(CONTACT.names):
        raise ApiError("invalid_answer", f"There is no field called {min(unknown)}.")
    # Fields with an error have no clean value, so an untouched one keeps its error
    kept_errors = {name: code for name, code in row.errors.items() if name not in body.clean}
    clean, errors = check_row({**row.clean, **body.clean}, date.today())
    # What the person typed stays visible even when it does not fit
    rejected = {name: body.clean[name] for name in errors if body.clean.get(name)}
    if rejected:
        name = next(iter(rejected))
        reason = describe_error(errors[name])
        raise ApiError("invalid_answer", f"{CONTACT.field(name).label}: {reason}.")
    row.clean = clean
    row.errors = {**errors, **kept_errors}
    row.status = "needs_fix" if row.errors else "ready"
    row.duplicate_of = None
    await session.flush()
    await recheck_duplicates(session, found.id)
    await session.flush()
    return (await _row_views(session, found.id, [row]))[0]


@router.post("/{import_id}/load", status_code=202, operation_id="loadImport")
async def load_import(
    request: Request, found: ImportToChange, body: LoadRequest, session: Session, context: Context
) -> ImportView:
    """Sends the ready rows to a destination. Loading twice adds nothing."""
    if body.destination == "hubspot":
        if not is_owner(context.settings, request.headers.get("authorization")):
            raise ApiError("owner_only")
        if not context.settings.hubspot_enabled:
            raise ApiError("wrong_state", "HubSpot is switched off on this server.")
    if found.status not in CHANGEABLE:
        raise ApiError("wrong_state")
    any_row = select(ImportRow.id).where(
        ImportRow.import_id == found.id, ImportRow.status.in_(LOADABLE)
    )
    if await session.scalar(any_row.limit(1)) is None:
        raise ApiError("wrong_state", "There are no ready rows to load.")
    load = Load(import_id=found.id, destination=body.destination)
    session.add(load)
    await move_import(session, found.id, "loading")
    await session.flush()
    await defer(context.jobs, session, "load_import", found.id, load_id=str(load.id))
    return await import_view(session, found, context.settings)


@router.get(
    "/{import_id}/export.csv",
    operation_id="exportRows",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
async def export_rows(found: OwnImport, session: Session) -> Response:
    """The clean rows, without duplicates and rows that need fixing."""
    query = (
        select(ImportRow.clean)
        .where(ImportRow.import_id == found.id, ImportRow.status.in_(LOADABLE))
        .order_by(ImportRow.row_number)
    )
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CONTACT.names)
    for clean in await session.scalars(query):
        writer.writerow([safe_cell(name, clean[name]) for name in CONTACT.names])
    headers = {"Content-Disposition": 'attachment; filename="rowbridge-contacts.csv"'}
    return Response(buffer.getvalue(), media_type="text/csv; charset=utf-8", headers=headers)


def safe_cell(field: str, value: str | None) -> str:
    """Spreadsheet programs run cells that start like a formula, so those get a quote in front."""
    if value is None:
        return ""
    is_phone = field == "phone" and re.fullmatch(r"\+[0-9]{7,15}", value) is not None
    return f"'{value}" if value.startswith(("=", "+", "-", "@", "\t")) and not is_phone else value


@router.delete("/{import_id}", status_code=204, operation_id="deleteImport")
async def delete_import(found: ImportToChange, session: Session) -> None:
    """Deletes the import, its rows and its saved agent state now."""
    await forget_agent_state(session, found.id)
    await session.delete(found)

"""What request handlers need: settings, a database session, the job queue and the workspace."""

import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import procrastinate
import structlog
from fastapi import Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from rowbridge.api.errors import ApiError
from rowbridge.db.engine import Sessions
from rowbridge.db.imports import find_import
from rowbridge.db.tables import Import, Workspace, utc_now
from rowbridge.settings import Settings

COOKIE = "rowbridge_workspace"
COOKIE_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class AppContext:
    settings: Settings
    sessions: Sessions
    jobs: procrastinate.App


def get_context(request: Request) -> AppContext:
    context: AppContext = request.app.state.context
    return context


type Context = Annotated[AppContext, Depends(get_context)]


async def get_session(context: Context) -> AsyncIterator[AsyncSession]:
    """One transaction for each request: committed when the handler returns."""
    async with context.sessions.begin() as session:
        yield session


# `function` ends the transaction before the response goes out, so a client that asks again
# at once sees what it just changed
type Session = Annotated[AsyncSession, Depends(get_session, scope="function")]


def _signature(settings: Settings, workspace_id: uuid.UUID) -> str:
    key = settings.session_secret.get_secret_value().encode()
    return hmac.new(key, workspace_id.bytes, hashlib.sha256).hexdigest()


def read_cookie(settings: Settings, cookie: str | None) -> uuid.UUID | None:
    raw_id, _, signature = (cookie or "").partition(".")
    try:
        workspace_id = uuid.UUID(raw_id)
    except ValueError:
        return None
    expected = _signature(settings, workspace_id)
    return workspace_id if hmac.compare_digest(signature.encode(), expected.encode()) else None


def write_cookie(settings: Settings, response: Response, workspace_id: uuid.UUID) -> None:
    response.set_cookie(
        COOKIE,
        f"{workspace_id}.{_signature(settings, workspace_id)}",
        max_age=COOKIE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.app_env == "production",
    )


async def current_workspace(
    request: Request, context: Context, session: Session
) -> Workspace | None:
    workspace_id = read_cookie(context.settings, request.cookies.get(COOKIE))
    workspace = await session.get(Workspace, workspace_id) if workspace_id else None
    if workspace is not None:
        workspace.last_seen_at = utc_now()
    return workspace


type MaybeWorkspace = Annotated[Workspace | None, Depends(current_workspace)]


async def _find_own(
    import_id: uuid.UUID, workspace: Workspace | None, session: AsyncSession, *, lock: bool
) -> Import:
    """The import if it belongs to the caller. Otherwise 404, as if it did not exist."""
    structlog.contextvars.bind_contextvars(import_id=str(import_id))
    found = await find_import(session, workspace.id, import_id, lock=lock) if workspace else None
    if found is None:
        raise ApiError("not_found")
    return found


async def own_import(import_id: uuid.UUID, workspace: MaybeWorkspace, session: Session) -> Import:
    return await _find_own(import_id, workspace, session, lock=False)


async def own_import_to_change(
    import_id: uuid.UUID, workspace: MaybeWorkspace, session: Session
) -> Import:
    return await _find_own(import_id, workspace, session, lock=True)


type OwnImport = Annotated[Import, Depends(own_import)]
type ImportToChange = Annotated[Import, Depends(own_import_to_change)]
"""Locked until the request ends, so two clicks cannot start the same work twice."""


def is_owner(settings: Settings, authorization: str | None) -> bool:
    given = (authorization or "").removeprefix("Bearer ").encode()
    # The placeholder is public, so it never opens anything
    token = settings.admin_token.get_secret_value()
    return token != "change-me" and hmac.compare_digest(given, token.encode())


def require_owner(context: Context, authorization: Annotated[str | None, Header()] = None) -> None:
    if not is_owner(context.settings, authorization):
        raise ApiError("owner_only")

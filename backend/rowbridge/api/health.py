"""Health checks: is the process up, and can it reach the database?"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel

from rowbridge.db.engine import database_is_up

router = APIRouter(tags=["health"])


class Health(BaseModel):
    status: Literal["ok"]


class Readiness(BaseModel):
    status: Literal["ready", "not_ready"]
    database: Literal["up", "down"]


async def check_database(request: Request) -> bool:
    return await database_is_up(request.app.state.engine)


@router.get("/healthz", operation_id="getHealth")
async def healthz() -> Health:
    return Health(status="ok")


@router.get(
    "/readyz",
    operation_id="getReadiness",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": Readiness}},
)
async def readyz(
    response: Response, database_up: Annotated[bool, Depends(check_database)]
) -> Readiness:
    if database_up:
        return Readiness(status="ready", database="up")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Readiness(status="not_ready", database="down")

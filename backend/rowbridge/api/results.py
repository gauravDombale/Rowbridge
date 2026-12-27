"""The published evaluation results, and the owner's statistics."""

import json
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import ColumnElement, Date, case, cast, func, select
from sqlalchemy.orm import InstrumentedAttribute

from rowbridge.api.context import Session, require_owner
from rowbridge.api.errors import ErrorBody
from rowbridge.api.models import DayStats, ResultsView, StatsView
from rowbridge.db.tables import Import, LlmCall
from rowbridge.settings import LATEST_RESULTS

STATS_DAYS = 30
router = APIRouter(responses={"4XX": {"model": ErrorBody}})


@router.get("/results", operation_id="getResults", tags=["results"])
async def get_results() -> ResultsView:
    """The latest published results file, exactly as it was saved."""
    if not LATEST_RESULTS.exists():
        return ResultsView(available=False, results=None)
    return ResultsView(available=True, results=json.loads(LATEST_RESULTS.read_text()))


@router.get(
    "/admin/stats", operation_id="getStats", tags=["admin"], dependencies=[Depends(require_owner)]
)
async def get_stats(session: Session) -> StatsView:
    """Cost, speed and errors by day, newest first."""
    since = datetime.now(UTC) - timedelta(days=STATS_DAYS)

    def day(column: InstrumentedAttribute[datetime]) -> ColumnElement[date]:
        return cast(func.timezone("UTC", column), Date)

    imports = (
        select(
            day(Import.created_at).label("day"),
            func.count(),
            func.count(case((Import.status == "failed", 1))),
        )
        .where(Import.created_at >= since)
        .group_by("day")
    )
    calls = (
        select(
            day(LlmCall.created_at).label("day"),
            func.count(),
            func.count(case((LlmCall.outcome != "ok", 1))),
            func.sum(LlmCall.cost_usd),
            func.percentile_cont(0.5).within_group(LlmCall.latency_ms),
        )
        .where(LlmCall.created_at >= since)
        .group_by("day")
    )
    by_day: dict[str, DayStats] = {}

    def entry(key: object) -> DayStats:
        empty = DayStats(
            day=str(key), imports=0, failed_imports=0, calls=0, failed_calls=0, cost_usd=0,
            median_latency_ms=None,
        )  # fmt: skip
        return by_day.setdefault(str(key), empty)

    for key, count, failed in await session.execute(imports):
        stats = entry(key)
        stats.imports, stats.failed_imports = count, failed
    for key, count, failed, cost, latency in await session.execute(calls):
        stats = entry(key)
        stats.calls, stats.failed_calls, stats.cost_usd = count, failed, float(cost or 0)
        stats.median_latency_ms = latency
    return StatsView(days=sorted(by_day.values(), key=lambda stats: stats.day, reverse=True))

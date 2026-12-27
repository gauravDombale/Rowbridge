"""Counters in fixed windows, for rate limits and for the budget."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from rowbridge.db.tables import UsageCounter

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def window_start(now: datetime, length: timedelta) -> datetime:
    seconds = int(length.total_seconds())
    return datetime.fromtimestamp(int(now.timestamp()) // seconds * seconds, UTC)


async def add_within(
    session: AsyncSession, key: str, window: datetime, amount: int, limit: int
) -> bool:
    """Adds to a counter unless that would pass the limit. Safe when many requests race."""
    if amount > limit:
        return False
    new = insert(UsageCounter).values(key=key, window_start=window, count=amount)
    statement = new.on_conflict_do_update(
        index_elements=[UsageCounter.key, UsageCounter.window_start],
        set_={"count": UsageCounter.count + amount},
        where=UsageCounter.count + amount <= limit,
    ).returning(UsageCounter.count)
    return await session.scalar(statement) is not None


async def give_back(session: AsyncSession, key: str, window: datetime, amount: int) -> None:
    await session.execute(
        update(UsageCounter)
        .where(UsageCounter.key == key, UsageCounter.window_start == window)
        .values(count=UsageCounter.count - amount)
    )

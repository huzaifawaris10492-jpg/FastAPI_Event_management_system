"""Event queries and the atomic seat-inventory statements."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Category, Event
from app.models.enums import EventStatus
from app.repositories.common import count_rows, escape_like

SORT_COLUMNS: dict[str, Any] = {
    "start_at": Event.start_at,
    "price": Event.price_cents,
    "published_at": Event.published_at,
}


@dataclass(frozen=True)
class EventFilters:
    q: str | None = None
    category_id: int | None = None
    category_slug: str | None = None
    start_from: datetime | None = None
    start_to: datetime | None = None
    city: str | None = None
    venue: str | None = None
    min_price_cents: int | None = None
    max_price_cents: int | None = None
    available_only: bool = False
    status: EventStatus | None = None
    organizer_id: int | None = None


async def get_by_id(session: AsyncSession, event_id: int, *, fresh: bool = False) -> Event | None:
    return await session.get(Event, event_id, populate_existing=fresh)


async def search(
    session: AsyncSession,
    filters: EventFilters,
    *,
    sort: str,
    descending: bool,
    offset: int,
    limit: int,
) -> tuple[list[Event], int]:
    """Filter, sort and paginate in the database."""
    stmt = select(Event)
    if filters.status is not None:
        stmt = stmt.where(Event.status == filters.status)
    if filters.organizer_id is not None:
        stmt = stmt.where(Event.organizer_id == filters.organizer_id)
    if filters.q:
        pattern = f"%{escape_like(filters.q.lower())}%"
        stmt = stmt.where(
            func.lower(Event.title).like(pattern, escape="\\")
            | func.lower(Event.description).like(pattern, escape="\\")
        )
    if filters.category_id is not None:
        stmt = stmt.where(Event.category_id == filters.category_id)
    if filters.category_slug:
        stmt = stmt.where(Event.category_id.in_(select(Category.id).where(Category.slug == filters.category_slug)))
    if filters.start_from is not None:
        stmt = stmt.where(Event.start_at >= filters.start_from)
    if filters.start_to is not None:
        stmt = stmt.where(Event.start_at <= filters.start_to)
    if filters.city:
        stmt = stmt.where(func.lower(Event.city) == filters.city.lower())
    if filters.venue:
        stmt = stmt.where(func.lower(Event.venue).like(f"%{escape_like(filters.venue.lower())}%", escape="\\"))
    if filters.min_price_cents is not None:
        stmt = stmt.where(Event.price_cents >= filters.min_price_cents)
    if filters.max_price_cents is not None:
        stmt = stmt.where(Event.price_cents <= filters.max_price_cents)
    if filters.available_only:
        stmt = stmt.where(Event.seats_taken < Event.capacity)

    total = await count_rows(session, stmt)
    column = SORT_COLUMNS[sort]
    order = column.desc() if descending else column.asc()
    # `id` as a tie-breaker keeps pagination stable.
    rows = await session.execute(stmt.order_by(order, Event.id).offset(offset).limit(limit))
    return list(rows.scalars()), total


async def reserve_seats(session: AsyncSession, event_id: int, quantity: int) -> bool:
    """Atomically take seats from a published event. False when it is full or not open."""
    result = await session.execute(
        update(Event)
        .where(
            Event.id == event_id,
            Event.status == EventStatus.published,
            Event.seats_taken + quantity <= Event.capacity,
        )
        .values(seats_taken=Event.seats_taken + quantity)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def release_seats(session: AsyncSession, event_id: int, quantity: int) -> None:
    result = await session.execute(
        update(Event)
        .where(Event.id == event_id, Event.seats_taken >= quantity)
        .values(seats_taken=Event.seats_taken - quantity)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:  # would mean the counter drifted: fail loudly and roll back
        raise RuntimeError(f"Seat counter underflow for event {event_id}")


async def set_capacity(session: AsyncSession, event_id: int, capacity: int) -> bool:
    """Change capacity unless it would drop below the seats already taken."""
    result = await session.execute(
        update(Event)
        .where(Event.id == event_id, Event.seats_taken <= capacity)
        .values(capacity=capacity)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def transition_status(
    session: AsyncSession, event_id: int, from_statuses: tuple[EventStatus, ...], **values: Any
) -> bool:
    """Compare-and-set the event status; False when another request changed it first."""
    result = await session.execute(
        update(Event)
        .where(Event.id == event_id, Event.status.in_(from_statuses))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def next_waitlist_sequence(session: AsyncSession, event_id: int) -> int:
    """Atomically hand out the next waitlist sequence number for an event."""
    await session.execute(
        update(Event)
        .where(Event.id == event_id)
        .values(waitlist_seq=Event.waitlist_seq + 1)
        .execution_options(synchronize_session=False)
    )
    result = await session.execute(select(Event.waitlist_seq).where(Event.id == event_id))
    return int(result.scalar_one())

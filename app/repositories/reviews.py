from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Review
from app.models.enums import BookingStatus, ReviewStatus
from app.repositories.common import count_rows


async def get_for_attendee(session: AsyncSession, event_id: int, attendee_id: int) -> Review | None:
    stmt = select(Review).where(Review.event_id == event_id, Review.attendee_id == attendee_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def has_attended(session: AsyncSession, event_id: int, attendee_id: int) -> bool:
    stmt = (
        select(func.count())
        .select_from(Booking)
        .where(
            Booking.event_id == event_id,
            Booking.attendee_id == attendee_id,
            Booking.status == BookingStatus.attended,
        )
    )
    return int((await session.execute(stmt)).scalar_one()) > 0


async def rating_summary(session: AsyncSession, event_id: int) -> tuple[float | None, int]:
    """Average rating and count over visible reviews."""
    stmt = select(func.avg(Review.rating), func.count(Review.id)).where(
        Review.event_id == event_id, Review.status == ReviewStatus.visible
    )
    average, count = (await session.execute(stmt)).one()
    return (round(float(average), 2) if average is not None else None), int(count)


async def list_reviews(
    session: AsyncSession,
    *,
    event_id: int | None,
    status: ReviewStatus | None,
    offset: int,
    limit: int,
) -> tuple[list[Review], int]:
    stmt = select(Review)
    if event_id is not None:
        stmt = stmt.where(Review.event_id == event_id)
    if status is not None:
        stmt = stmt.where(Review.status == status)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(Review.created_at.desc(), Review.id.desc()).offset(offset).limit(limit))
    return list(rows.scalars()), total

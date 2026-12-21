from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking, Event, Payment, User, WaitlistEntry
from app.models.enums import (
    ACTIVE_BOOKING_STATUSES,
    BookingPaymentStatus,
    BookingStatus,
    PaymentStatus,
    WaitlistStatus,
)
from app.repositories.common import count_rows


async def get_by_reference(session: AsyncSession, reference: str, *, fresh: bool = False) -> Booking | None:
    stmt = select(Booking).where(Booking.reference == reference)
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_by_idempotency_key(session: AsyncSession, attendee_id: int, key: str) -> Booking | None:
    stmt = select(Booking).where(Booking.attendee_id == attendee_id, Booking.idempotency_key == key)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_active_for_attendee(session: AsyncSession, event_id: int, attendee_id: int) -> Booking | None:
    stmt = select(Booking).where(
        Booking.event_id == event_id,
        Booking.attendee_id == attendee_id,
        Booking.status.in_(ACTIVE_BOOKING_STATUSES),
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_for_attendee(
    session: AsyncSession, attendee_id: int, *, status: BookingStatus | None, offset: int, limit: int
) -> tuple[list[Booking], int]:
    stmt = select(Booking).where(Booking.attendee_id == attendee_id)
    if status is not None:
        stmt = stmt.where(Booking.status == status)
    total = await count_rows(session, stmt)
    rows = await session.execute(
        stmt.order_by(Booking.created_at.desc(), Booking.id.desc()).offset(offset).limit(limit)
    )
    return list(rows.scalars()), total


async def list_attendees(
    session: AsyncSession, event_id: int, *, status: BookingStatus | None, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    base = select(Booking, User).join(User, User.id == Booking.attendee_id).where(Booking.event_id == event_id)
    if status is not None:
        base = base.where(Booking.status == status)
    total = await count_rows(session, base)
    rows = await session.execute(base.order_by(Booking.created_at, Booking.id).offset(offset).limit(limit))
    items = [
        {
            "booking_reference": booking.reference,
            "attendee_id": user.id,
            "name": user.name,
            "email": user.email,
            "quantity": booking.quantity,
            "status": booking.status,
            "payment_status": booking.payment_status,
            "total": booking.total,
            "created_at": booking.created_at,
        }
        for booking, user in rows.all()
    ]
    return items, total


async def active_booking_count(session: AsyncSession, event_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(Booking)
        .where(Booking.event_id == event_id, Booking.status.in_(ACTIVE_BOOKING_STATUSES))
    )
    return int((await session.execute(stmt)).scalar_one())


async def active_attendee_ids(session: AsyncSession, event_id: int) -> list[int]:
    stmt = select(Booking.attendee_id).where(
        Booking.event_id == event_id,
        Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed)),
    )
    return list((await session.execute(stmt)).scalars())


async def list_expired_pending(
    session: AsyncSession, now: datetime, *, event_id: int | None = None, limit: int = 200
) -> list[Booking]:
    stmt = select(Booking).where(Booking.status == BookingStatus.pending, Booking.expires_at <= now)
    if event_id is not None:
        stmt = stmt.where(Booking.event_id == event_id)
    return list((await session.execute(stmt.order_by(Booking.expires_at).limit(limit))).scalars())


async def list_open_for_event(session: AsyncSession, event_id: int) -> list[Booking]:
    stmt = (
        select(Booking)
        .where(
            Booking.event_id == event_id,
            Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed)),
        )
        .order_by(Booking.id)
    )
    return list((await session.execute(stmt)).scalars())


async def cancel_if_open(
    session: AsyncSession,
    booking_id: int,
    *,
    reason: str,
    now: datetime,
    unpaid_becomes: BookingPaymentStatus | None,
) -> bool:
    """Compare-and-set a pending/confirmed booking to cancelled.

    A paid booking becomes 'refunded' in the same statement, so a payment that wins a race
    against this cancellation can never be left paid-but-cancelled.
    """
    payment_status = case(
        (Booking.payment_status == BookingPaymentStatus.paid, BookingPaymentStatus.refunded),
        else_=unpaid_becomes if unpaid_becomes is not None else Booking.payment_status,
    )
    result = await session.execute(
        update(Booking)
        .where(
            Booking.id == booking_id,
            Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed)),
        )
        .values(
            status=BookingStatus.cancelled,
            payment_status=payment_status,
            cancel_reason=reason,
            cancelled_at=now,
            expires_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def confirm_after_payment(session: AsyncSession, booking_id: int, now: datetime) -> bool:
    result = await session.execute(
        update(Booking)
        .where(
            Booking.id == booking_id,
            Booking.status == BookingStatus.pending,
            Booking.payment_status == BookingPaymentStatus.unpaid,
        )
        .values(
            status=BookingStatus.confirmed, payment_status=BookingPaymentStatus.paid, confirmed_at=now, expires_at=None
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def mark_attended(session: AsyncSession, booking_id: int) -> bool:
    result = await session.execute(
        update(Booking)
        .where(Booking.id == booking_id, Booking.status == BookingStatus.confirmed)
        .values(status=BookingStatus.attended)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def claim_coupon_release(session: AsyncSession, booking_id: int) -> bool:
    """Flag a booking's coupon use as released exactly once."""
    result = await session.execute(
        update(Booking)
        .where(Booking.id == booking_id, Booking.coupon_released.is_(False))
        .values(coupon_released=True)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def refund_payments(session: AsyncSession, booking_id: int) -> None:
    await session.execute(
        update(Payment)
        .where(Payment.booking_id == booking_id, Payment.status == PaymentStatus.successful)
        .values(status=PaymentStatus.refunded)
        .execution_options(synchronize_session=False)
    )


# --- waitlist ---------------------------------------------------------------------------------


async def get_waiting_entry(session: AsyncSession, event_id: int, attendee_id: int) -> WaitlistEntry | None:
    stmt = select(WaitlistEntry).where(
        WaitlistEntry.event_id == event_id,
        WaitlistEntry.attendee_id == attendee_id,
        WaitlistEntry.status == WaitlistStatus.waiting,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def latest_waitlist_entry(session: AsyncSession, event_id: int, attendee_id: int) -> WaitlistEntry | None:
    stmt = (
        select(WaitlistEntry)
        .where(WaitlistEntry.event_id == event_id, WaitlistEntry.attendee_id == attendee_id)
        .order_by(WaitlistEntry.sequence.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def waiting_entries(session: AsyncSession, event_id: int, limit: int = 50) -> list[WaitlistEntry]:
    stmt = (
        select(WaitlistEntry)
        .where(WaitlistEntry.event_id == event_id, WaitlistEntry.status == WaitlistStatus.waiting)
        .order_by(WaitlistEntry.sequence)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars())


async def waitlist_position(session: AsyncSession, entry: WaitlistEntry) -> int:
    stmt = (
        select(func.count())
        .select_from(WaitlistEntry)
        .where(
            WaitlistEntry.event_id == entry.event_id,
            WaitlistEntry.status == WaitlistStatus.waiting,
            WaitlistEntry.sequence <= entry.sequence,
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def set_waitlist_status(
    session: AsyncSession,
    entry_id: int,
    *,
    from_status: WaitlistStatus,
    to_status: WaitlistStatus,
    booking_reference: str | None = None,
) -> bool:
    values: dict[str, Any] = {"status": to_status}
    if booking_reference is not None:
        values["booking_reference"] = booking_reference
    result = await session.execute(
        update(WaitlistEntry)
        .where(WaitlistEntry.id == entry_id, WaitlistEntry.status == from_status)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def expire_promoted_entry(session: AsyncSession, booking_reference: str) -> None:
    await session.execute(
        update(WaitlistEntry)
        .where(WaitlistEntry.booking_reference == booking_reference, WaitlistEntry.status == WaitlistStatus.promoted)
        .values(status=WaitlistStatus.expired)
        .execution_options(synchronize_session=False)
    )


async def leave_waitlist_for_user(session: AsyncSession, event_id: int, attendee_id: int) -> None:
    await session.execute(
        update(WaitlistEntry)
        .where(
            WaitlistEntry.event_id == event_id,
            WaitlistEntry.attendee_id == attendee_id,
            WaitlistEntry.status == WaitlistStatus.waiting,
        )
        .values(status=WaitlistStatus.left)
        .execution_options(synchronize_session=False)
    )


async def expire_all_waiting(session: AsyncSession, event_id: int) -> list[int]:
    """Close the whole queue (event cancelled) and return the affected attendee ids."""
    ids = list(
        (
            await session.execute(
                select(WaitlistEntry.attendee_id).where(
                    WaitlistEntry.event_id == event_id, WaitlistEntry.status == WaitlistStatus.waiting
                )
            )
        ).scalars()
    )
    await session.execute(
        update(WaitlistEntry)
        .where(WaitlistEntry.event_id == event_id, WaitlistEntry.status == WaitlistStatus.waiting)
        .values(status=WaitlistStatus.expired)
        .execution_options(synchronize_session=False)
    )
    return ids


async def list_waitlist(
    session: AsyncSession, event_id: int, *, offset: int, limit: int
) -> tuple[list[WaitlistEntry], int]:
    stmt = select(WaitlistEntry).where(WaitlistEntry.event_id == event_id)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(WaitlistEntry.sequence).offset(offset).limit(limit))
    return list(rows.scalars()), total


async def event_for_booking(session: AsyncSession, booking: Booking) -> Event | None:
    return await session.get(Event, booking.event_id)

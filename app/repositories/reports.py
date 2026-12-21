"""Aggregation queries for dashboards and admin reports (all done in SQL)."""

from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import from_cents
from app.models import AuditLog, Booking, Event, Payment, User
from app.models.enums import BookingPaymentStatus, BookingStatus
from app.repositories.common import count_rows

_CONFIRMED_LIKE = (BookingStatus.confirmed, BookingStatus.attended)


def _metric_columns() -> list[Any]:
    """Aggregate expressions shared by the summary and per-event rows."""
    return [
        func.count(Booking.id).label("registrations"),
        func.coalesce(func.sum(case((Booking.status.in_(_CONFIRMED_LIKE), Booking.quantity), else_=0)), 0).label(
            "confirmed_seats"
        ),
        func.coalesce(func.sum(case((Booking.status == BookingStatus.pending, Booking.quantity), else_=0)), 0).label(
            "pending_seats"
        ),
        func.coalesce(func.sum(case((Booking.status == BookingStatus.cancelled, 1), else_=0)), 0).label(
            "cancelled_bookings"
        ),
        func.coalesce(func.sum(case((Booking.status == BookingStatus.attended, Booking.quantity), else_=0)), 0).label(
            "attended_seats"
        ),
        func.coalesce(
            func.sum(case((Booking.payment_status == BookingPaymentStatus.paid, Booking.total_cents), else_=0)), 0
        ).label("revenue_cents"),
    ]


def _metrics_dict(row: Any) -> dict[str, Any]:
    return {
        "registrations": int(row.registrations),
        "confirmed_seats": int(row.confirmed_seats),
        "pending_seats": int(row.pending_seats),
        "cancelled_bookings": int(row.cancelled_bookings),
        "attended_seats": int(row.attended_seats),
        "revenue": from_cents(int(row.revenue_cents)),
    }


def _period(date_from: datetime | None, date_to: datetime | None) -> list[Any]:
    conditions = []
    if date_from is not None:
        conditions.append(Booking.created_at >= date_from)
    if date_to is not None:
        conditions.append(Booking.created_at <= date_to)
    return conditions


async def dashboard_summary(
    session: AsyncSession, *, organizer_id: int | None, date_from: datetime | None, date_to: datetime | None
) -> dict[str, Any]:
    stmt = select(*_metric_columns()).select_from(Booking).join(Event, Event.id == Booking.event_id)
    if organizer_id is not None:
        stmt = stmt.where(Event.organizer_id == organizer_id)
    for condition in _period(date_from, date_to):
        stmt = stmt.where(condition)
    return _metrics_dict((await session.execute(stmt)).one())


async def dashboard_events(
    session: AsyncSession,
    *,
    organizer_id: int | None,
    date_from: datetime | None,
    date_to: datetime | None,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """One row per event (including events with no bookings in the period)."""
    on_clause = and_(Booking.event_id == Event.id, *_period(date_from, date_to))
    stmt = (
        select(Event.id, Event.title, Event.status, Event.start_at, Event.capacity, *_metric_columns())
        .select_from(Event)
        .outerjoin(Booking, on_clause)
        .group_by(Event.id)
    )
    if organizer_id is not None:
        stmt = stmt.where(Event.organizer_id == organizer_id)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(Event.start_at.desc(), Event.id.desc()).offset(offset).limit(limit))
    items = [
        {
            "event_id": row.id,
            "title": row.title,
            "status": row.status.value,
            "start_at": row.start_at,
            "capacity": row.capacity,
            **_metrics_dict(row),
        }
        for row in rows.all()
    ]
    return items, total


async def _group_count(session: AsyncSession, column: Any) -> dict[str, int]:
    rows = await session.execute(select(column, func.count()).group_by(column))
    return {(key.value if hasattr(key, "value") else str(key)): int(count) for key, count in rows.all()}


async def admin_summary(
    session: AsyncSession, *, date_from: datetime | None, date_to: datetime | None
) -> dict[str, Any]:
    booking_period = _period(date_from, date_to)

    seats_rows = await session.execute(
        select(Booking.status, func.coalesce(func.sum(Booking.quantity), 0), func.count())
        .where(*booking_period)
        .group_by(Booking.status)
    )
    seats_by_status: dict[str, int] = {}
    bookings_by_status: dict[str, int] = {}
    for status, seats, count in seats_rows.all():
        seats_by_status[status.value] = int(seats)
        bookings_by_status[status.value] = int(count)

    payment_conditions = []
    if date_from is not None:
        payment_conditions.append(Payment.created_at >= date_from)
    if date_to is not None:
        payment_conditions.append(Payment.created_at <= date_to)
    payment_rows = await session.execute(
        select(Payment.status, func.count(), func.coalesce(func.sum(Payment.amount_cents), 0))
        .where(*payment_conditions)
        .group_by(Payment.status)
    )
    payments = {
        status.value: {"count": int(count), "amount": from_cents(int(amount))}
        for status, count, amount in payment_rows.all()
    }

    revenue_cents = (
        await session.execute(
            select(func.coalesce(func.sum(Booking.total_cents), 0)).where(
                Booking.payment_status == BookingPaymentStatus.paid, *booking_period
            )
        )
    ).scalar_one()
    refunded_cents = (
        await session.execute(
            select(func.coalesce(func.sum(Booking.total_cents), 0)).where(
                Booking.payment_status == BookingPaymentStatus.refunded, *booking_period
            )
        )
    ).scalar_one()
    coupon_count, coupon_discount = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Booking.discount_cents), 0)).where(
                Booking.coupon_id.is_not(None),
                Booking.status.in_(_CONFIRMED_LIKE + (BookingStatus.pending,)),
                *booking_period,
            )
        )
    ).one()

    inactive = (
        await session.execute(select(func.count()).select_from(User).where(User.is_active.is_(False)))
    ).scalar_one()
    return {
        "users_by_role": await _group_count(session, User.role),
        "inactive_users": int(inactive),
        "events_by_status": await _group_count(session, Event.status),
        "bookings_by_status": bookings_by_status,
        "seats_by_booking_status": seats_by_status,
        "payments_by_status": payments,
        "net_revenue": from_cents(int(revenue_cents)),
        "refunded_total": from_cents(int(refunded_cents)),
        "coupon_redemptions": int(coupon_count),
        "coupon_discount_total": from_cents(int(coupon_discount)),
    }


async def list_audit_logs(
    session: AsyncSession,
    *,
    actor_id: int | None,
    action: str | None,
    resource_type: str | None,
    date_from: datetime | None,
    date_to: datetime | None,
    offset: int,
    limit: int,
) -> tuple[list[AuditLog], int]:
    stmt = select(AuditLog)
    if actor_id is not None:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type)
    if date_from is not None:
        stmt = stmt.where(AuditLog.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(AuditLog.created_at <= date_to)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(AuditLog.id.desc()).offset(offset).limit(limit))
    return list(rows.scalars()), total

"""Booking lifecycle: create, cancel, expire, attend, and waitlist promotion.

Concurrency model (works on PostgreSQL and SQLite): seats are taken with one atomic
conditional UPDATE on the event row, and every state change is a compare-and-set on the
booking row. Nothing relies on read-then-write checks for capacity or status.
"""

import logging
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.exceptions import BadRequest, Conflict, NotFound
from app.database.session import transaction
from app.models import Booking, Event, User
from app.models.enums import (
    BookingPaymentStatus,
    BookingSource,
    BookingStatus,
    EventStatus,
    NotificationType,
    Role,
    WaitlistStatus,
)
from app.repositories import bookings as repo
from app.repositories import coupons as coupons_repo
from app.repositories import events as events_repo
from app.repositories import users as users_repo
from app.services import audit_service, coupon_service
from app.services.notification_service import notify

logger = logging.getLogger(__name__)

_REFERENCE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def new_reference() -> str:
    return "BK-" + "".join(secrets.choice(_REFERENCE_ALPHABET) for _ in range(10))


def _hold_until(now: datetime) -> datetime:
    return now + timedelta(minutes=get_settings().pending_hold_minutes)


def _build_booking(
    event: Event,
    attendee_id: int,
    quantity: int,
    now: datetime,
    *,
    discount_cents: int = 0,
    coupon: Any = None,
    idempotency_key: str | None = None,
    source: BookingSource = BookingSource.direct,
) -> Booking:
    """Create a booking with a price snapshot. Free (or fully discounted) bookings confirm immediately."""
    subtotal = event.price_cents * quantity
    total = subtotal - discount_cents
    free = total == 0
    return Booking(
        reference=new_reference(),
        event_id=event.id,
        attendee_id=attendee_id,
        event_title=event.title,
        quantity=quantity,
        unit_price_cents=event.price_cents,
        subtotal_cents=subtotal,
        discount_cents=discount_cents,
        total_cents=total,
        coupon_id=coupon.id if coupon else None,
        coupon_code=coupon.code if coupon else None,
        status=BookingStatus.confirmed if free else BookingStatus.pending,
        payment_status=BookingPaymentStatus.not_required if free else BookingPaymentStatus.unpaid,
        source=source,
        idempotency_key=idempotency_key,
        expires_at=None if free else _hold_until(now),
        confirmed_at=now if free else None,
    )


def _notify_created(session: AsyncSession, booking: Booking, *, from_waitlist: bool) -> None:
    if booking.status == BookingStatus.confirmed:
        message = f"Your booking {booking.reference} for '{booking.event_title}' is confirmed."
        type_ = NotificationType.waitlist_promoted if from_waitlist else NotificationType.booking_confirmed
        if from_waitlist:
            message = f"A seat opened up! {message}"
    elif from_waitlist:
        type_ = NotificationType.waitlist_promoted
        message = (
            f"A seat opened up for '{booking.event_title}'. Booking {booking.reference} is reserved for you "
            f"until {booking.expires_at:%Y-%m-%d %H:%M} UTC: pay before then to keep it."
        )
    else:
        return  # a plain pending reservation needs no notification
    notify(session, booking.attendee_id, type_, message, booking.reference)


# --- creation ---------------------------------------------------------------------------------


async def create_booking(
    session: AsyncSession,
    attendee: User,
    event_id: int,
    quantity: int,
    coupon_code: str | None,
    idempotency_key: str | None,
) -> tuple[Booking, bool]:
    """Return (booking, created). `created` is False when an idempotent replay returns the original."""
    attendee_id = attendee.id  # read now: a rollback below expires ORM instances
    if idempotency_key:
        replay = await _replay(session, attendee_id, idempotency_key, event_id, quantity)
        if replay is not None:
            return replay, False
    await expire_pending(session, event_id=event_id)  # free seats held by lapsed reservations first
    try:
        async with transaction(session):
            booking = await _create(session, attendee, event_id, quantity, coupon_code, idempotency_key)
    except IntegrityError as exc:
        # Unique constraints: same idempotency key, or a second live booking for this event.
        if idempotency_key:
            replay = await _replay(session, attendee_id, idempotency_key, event_id, quantity)
            if replay is not None:
                return replay, False
        raise Conflict("You already have an active booking for this event.", code="duplicate_booking") from exc
    return booking, True


async def _replay(session: AsyncSession, attendee_id: int, key: str, event_id: int, quantity: int) -> Booking | None:
    existing = await repo.get_by_idempotency_key(session, attendee_id, key)
    if existing is None:
        return None
    if existing.event_id != event_id or existing.quantity != quantity:
        raise Conflict("This Idempotency-Key was already used for a different request.", code="idempotency_key_reuse")
    return existing


async def _create(
    session: AsyncSession,
    attendee: User,
    event_id: int,
    quantity: int,
    coupon_code: str | None,
    idempotency_key: str | None,
) -> Booking:
    settings = get_settings()
    now = utcnow()
    event = await events_repo.get_by_id(session, event_id, fresh=True)
    if event is None or event.status == EventStatus.draft:
        raise NotFound("Event not found.")
    if event.status != EventStatus.published:
        raise Conflict("This event is not open for booking.", code="event_not_open")
    if now > event.registration_deadline:
        raise Conflict("Registration for this event has closed.", code="registration_closed")
    if quantity > settings.max_seats_per_booking:
        raise BadRequest(
            f"At most {settings.max_seats_per_booking} seats can be booked at once.", code="quantity_too_large"
        )

    subtotal = event.price_cents * quantity
    coupon = None
    discount = 0
    if coupon_code:
        coupon = await coupon_service.get_eligible_coupon(session, coupon_code, event, subtotal, now)
        discount = coupon_service.compute_discount(coupon, subtotal)

    # First write of the transaction: atomically take the seats.
    if not await events_repo.reserve_seats(session, event.id, quantity):
        fresh = await events_repo.get_by_id(session, event.id, fresh=True)
        if fresh is None or fresh.status != EventStatus.published:
            raise Conflict("This event is not open for booking.", code="event_not_open")
        raise Conflict(
            f"Only {fresh.seats_available} seat(s) left for this event.",
            code="insufficient_capacity",
            details=[{"field": "quantity", "message": f"seats_available={fresh.seats_available}"}],
        )
    if coupon is not None and not await coupons_repo.consume(session, coupon.id, now):
        raise Conflict("This coupon has reached its usage limit.", code="coupon_exhausted")

    booking = _build_booking(
        event, attendee.id, quantity, now, discount_cents=discount, coupon=coupon, idempotency_key=idempotency_key
    )
    session.add(booking)
    await session.flush()
    # Booking directly while queued supersedes the waitlist spot.
    await repo.leave_waitlist_for_user(session, event.id, attendee.id)
    _notify_created(session, booking, from_waitlist=False)
    return booking


# --- release / cancel / expire ----------------------------------------------------------------


async def release_booking(
    session: AsyncSession,
    booking: Booking,
    *,
    reason: str,
    now: datetime,
    unpaid_becomes: BookingPaymentStatus | None = None,
    promote: bool = True,
) -> bool:
    """Cancel an open booking and give everything back. Must run inside a transaction.

    Returns False (changing nothing) when another request already moved the booking on.
    """
    if not await repo.cancel_if_open(session, booking.id, reason=reason, now=now, unpaid_becomes=unpaid_becomes):
        return False
    await session.refresh(booking)
    await events_repo.release_seats(session, booking.event_id, booking.quantity)
    if booking.payment_status == BookingPaymentStatus.refunded:
        await repo.refund_payments(session, booking.id)
    elif booking.coupon_id is not None and await repo.claim_coupon_release(session, booking.id):
        await coupons_repo.release(session, booking.coupon_id)  # an unpaid booking gives its coupon use back
    if reason == "expired":
        await repo.expire_promoted_entry(session, booking.reference)
    if reason in {"user", "expired", "admin"}:
        notify(
            session,
            booking.attendee_id,
            NotificationType.booking_cancelled,
            _cancel_message(booking, reason),
            booking.reference,
        )
    if promote:
        await promote_waitlist(session, booking.event_id, now)
    return True


def _cancel_message(booking: Booking, reason: str) -> str:
    refund = " Your payment has been refunded." if booking.payment_status == BookingPaymentStatus.refunded else ""
    if reason == "expired":
        return f"Your reservation {booking.reference} expired because payment was not completed."
    return f"Your booking {booking.reference} for '{booking.event_title}' was cancelled.{refund}"


async def get_booking_for_user(session: AsyncSession, user: User, reference: str) -> Booking:
    """Visible to the attendee, the event's organizer and admins. Anyone else gets a 404."""
    booking = await repo.get_by_reference(session, reference)
    if booking is None:
        raise NotFound("Booking not found.")
    if user.role == Role.admin or booking.attendee_id == user.id:
        return booking
    event = await events_repo.get_by_id(session, booking.event_id)
    if event is not None and event.organizer_id == user.id:
        return booking
    raise NotFound("Booking not found.")


async def cancel_booking(session: AsyncSession, user: User, reference: str) -> Booking:
    booking = await repo.get_by_reference(session, reference)
    if booking is None or (booking.attendee_id != user.id and user.role != Role.admin):
        raise NotFound("Booking not found.")
    now = utcnow()
    if booking.status not in (BookingStatus.pending, BookingStatus.confirmed):
        raise Conflict(f"A {booking.status.value} booking cannot be cancelled.", code="booking_not_cancellable")
    event = await events_repo.get_by_id(session, booking.event_id)
    if user.role != Role.admin and booking.status == BookingStatus.confirmed and event is not None:
        cutoff = event.start_at - timedelta(hours=get_settings().cancellation_cutoff_hours)
        if now > cutoff:
            raise Conflict(
                "The cancellation deadline for this booking has passed.", code="cancellation_deadline_passed"
            )
    reason = "admin" if user.role == Role.admin and booking.attendee_id != user.id else "user"
    async with transaction(session):
        if not await release_booking(session, booking, reason=reason, now=now):
            raise Conflict("The booking was changed by another request.", code="booking_state_changed")
        if reason == "admin":
            audit_service.record(
                session, actor_id=user.id, action="booking.cancel", resource_type="booking", resource_id=reference
            )
    return booking


async def expire_pending(session: AsyncSession, *, event_id: int | None = None, now: datetime | None = None) -> int:
    """Release pending reservations whose hold has lapsed (lazily on booking, and by the sweeper)."""
    now = now or utcnow()
    stale = await repo.list_expired_pending(session, now, event_id=event_id)
    if not stale:
        return 0
    released = 0
    async with transaction(session):
        for booking in stale:
            if await release_booking(session, booking, reason="expired", now=now):
                released += 1
    return released


async def cancel_all_for_event(session: AsyncSession, event: Event, now: datetime) -> int:
    """Cancel every open booking of a cancelled event (refunding paid ones). Runs in the caller's transaction."""
    count = 0
    for booking in await repo.list_open_for_event(session, event.id):
        if await release_booking(session, booking, reason="event_cancelled", now=now, promote=False):
            refund = (
                " Your payment has been refunded." if booking.payment_status == BookingPaymentStatus.refunded else ""
            )
            notify(
                session,
                booking.attendee_id,
                NotificationType.event_cancelled,
                f"'{event.title}' was cancelled. Booking {booking.reference} is cancelled.{refund}",
                booking.reference,
            )
            count += 1
    for attendee_id in await repo.expire_all_waiting(session, event.id):
        notify(
            session,
            attendee_id,
            NotificationType.event_cancelled,
            f"'{event.title}' was cancelled; the waitlist is closed.",
            event.id,
        )
    return count


# --- attendance -------------------------------------------------------------------------------


async def mark_attended(session: AsyncSession, user: User, reference: str) -> Booking:
    booking = await repo.get_by_reference(session, reference)
    if booking is None:
        raise NotFound("Booking not found.")
    event = await events_repo.get_by_id(session, booking.event_id)
    if event is None or (user.role != Role.admin and event.organizer_id != user.id):
        raise NotFound("Booking not found.")
    if booking.status != BookingStatus.confirmed:
        raise Conflict("Only confirmed bookings can be marked as attended.", code="invalid_booking_state")
    if utcnow() < event.start_at:
        raise Conflict("The event has not started yet.", code="event_not_started")
    async with transaction(session):
        if not await repo.mark_attended(session, booking.id):
            raise Conflict("The booking was changed by another request.", code="booking_state_changed")
    await session.refresh(booking)
    return booking


# --- waitlist promotion -----------------------------------------------------------------------


async def promote_waitlist(session: AsyncSession, event_id: int, now: datetime | None = None) -> int:
    """Offer freed seats to the queue in strict order. Runs in the caller's transaction.

    Strict FIFO: if the first waiting entry does not fit, nobody behind it is served, so a
    large party is never starved by smaller ones. Each offer becomes a pending booking held
    for `pending_hold_minutes` (or a confirmed one when the event is free).
    """
    now = now or utcnow()
    event = await events_repo.get_by_id(session, event_id, fresh=True)
    if event is None or event.status != EventStatus.published or now > event.registration_deadline:
        return 0
    promoted = 0
    for entry in await repo.waiting_entries(session, event_id):
        if not await events_repo.reserve_seats(session, event_id, entry.quantity):
            break
        user = await users_repo.get_by_id(session, entry.attendee_id)
        already_booked = await repo.get_active_for_attendee(session, event_id, entry.attendee_id) is not None
        if user is None or not user.is_active or already_booked:
            await events_repo.release_seats(session, event_id, entry.quantity)
            await repo.set_waitlist_status(
                session, entry.id, from_status=WaitlistStatus.waiting, to_status=WaitlistStatus.expired
            )
            continue
        booking = _build_booking(event, entry.attendee_id, entry.quantity, now, source=BookingSource.waitlist)
        if not await repo.set_waitlist_status(
            session,
            entry.id,
            from_status=WaitlistStatus.waiting,
            to_status=WaitlistStatus.promoted,
            booking_reference=booking.reference,
        ):
            await events_repo.release_seats(session, event_id, entry.quantity)  # another worker took this entry
            continue
        session.add(booking)
        await session.flush()
        _notify_created(session, booking, from_waitlist=True)
        promoted += 1
    return promoted

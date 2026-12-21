"""Simulated payments. No card data is processed or stored; the gateway is a deterministic mock."""

import secrets
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import Conflict, NotFound
from app.database.session import transaction
from app.models import Payment, User
from app.models.enums import BookingPaymentStatus, BookingStatus, NotificationType, PaymentStatus
from app.repositories import bookings as repo
from app.repositories.common import count_rows
from app.services import booking_service
from app.services.notification_service import notify


@dataclass(frozen=True)
class GatewayResult:
    success: bool
    failure_reason: str | None = None


_TOKEN_OUTCOMES = {
    "tok_success": GatewayResult(True),
    "tok_declined": GatewayResult(False, "card_declined"),
    "tok_insufficient_funds": GatewayResult(False, "insufficient_funds"),
}


def charge(token: str) -> GatewayResult:
    """Mock gateway: the outcome depends only on the test token."""
    return _TOKEN_OUTCOMES[token]


class _StateChanged(Exception):
    """Another request moved the booking on while this one was paying."""


async def _existing_success(session: AsyncSession, booking_id: int) -> Payment | None:
    stmt = (
        select(Payment)
        .where(Payment.booking_id == booking_id, Payment.status.in_((PaymentStatus.successful, PaymentStatus.refunded)))
        .order_by(Payment.id)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def pay_booking(
    session: AsyncSession, user: User, reference: str, payment_token: str, idempotency_key: str | None
) -> tuple[Payment, bool]:
    """Return (payment, created). Repeating a request never charges or confirms twice."""
    booking = await repo.get_by_reference(session, reference, fresh=True)
    if booking is None or booking.attendee_id != user.id:
        raise NotFound("Booking not found.")

    if idempotency_key:
        stmt = select(Payment).where(Payment.booking_id == booking.id, Payment.idempotency_key == idempotency_key)
        replay = (await session.execute(stmt)).scalar_one_or_none()
        if replay is not None:
            return replay, False
    if booking.payment_status == BookingPaymentStatus.paid:
        existing = await _existing_success(session, booking.id)
        if existing is not None:
            return existing, False
    if booking.status != BookingStatus.pending:
        raise Conflict(f"A {booking.status.value} booking cannot be paid.", code="booking_not_payable")
    if booking.total_cents == 0:
        raise Conflict("This booking does not require payment.", code="payment_not_required")

    now = utcnow()
    if booking.expires_at is not None and booking.expires_at <= now:
        await booking_service.expire_pending(session, event_id=booking.event_id, now=now)
        raise Conflict("This reservation has expired.", code="reservation_expired")

    outcome = charge(payment_token)
    payment = Payment(
        booking_id=booking.id,
        booking_reference=booking.reference,
        payer_id=user.id,
        transaction_ref="TX-" + secrets.token_hex(8).upper(),
        amount_cents=booking.total_cents,  # always the server-side total
        status=PaymentStatus.successful if outcome.success else PaymentStatus.failed,
        failure_reason=outcome.failure_reason,
        idempotency_key=idempotency_key,
    )
    try:
        async with transaction(session):
            if outcome.success:
                if not await repo.confirm_after_payment(session, booking.id, now):
                    raise _StateChanged
                notify(
                    session,
                    user.id,
                    NotificationType.payment_successful,
                    f"Payment received for booking {booking.reference}. Your booking is confirmed.",
                    booking.reference,
                )
                notify(
                    session,
                    user.id,
                    NotificationType.booking_confirmed,
                    f"Your booking {booking.reference} for '{booking.event_title}' is confirmed.",
                    booking.reference,
                )
            else:
                released = await booking_service.release_booking(
                    session,
                    booking,
                    reason="payment_failed",
                    now=now,
                    unpaid_becomes=BookingPaymentStatus.failed,
                )
                if not released:
                    raise _StateChanged
                notify(
                    session,
                    user.id,
                    NotificationType.payment_failed,
                    f"Payment for booking {booking.reference} failed ({outcome.failure_reason}). "
                    "The reservation was released.",
                    booking.reference,
                )
            session.add(payment)
            await session.flush()
    except _StateChanged:
        await session.refresh(booking)
        existing = await _existing_success(session, booking.id)
        if booking.payment_status == BookingPaymentStatus.paid and existing is not None:
            return existing, False  # a concurrent identical request won: same outcome for the caller
        raise Conflict("The booking was changed by another request.", code="booking_state_changed") from None
    except IntegrityError as exc:
        raise Conflict("Duplicate payment request.", code="duplicate_payment") from exc
    return payment, True


async def list_my_payments(session: AsyncSession, user: User, *, offset: int, limit: int) -> tuple[list[Payment], int]:
    stmt = select(Payment).where(Payment.payer_id == user.id)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(Payment.id.desc()).offset(offset).limit(limit))
    return list(rows.scalars()), total

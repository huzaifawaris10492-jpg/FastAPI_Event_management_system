from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from app.models.enums import BookingPaymentStatus, BookingSource, BookingStatus, PaymentStatus, WaitlistStatus
from app.schemas.common import ORMModel, StrictModel


class BookingCreate(StrictModel):
    """Only quantity and an optional coupon are accepted: price, status and payment state are server-side."""

    quantity: int = Field(strict=True, ge=1, le=100)
    coupon_code: str | None = Field(default=None, min_length=1, max_length=40)


class BookingOut(ORMModel):
    reference: str
    event_id: int
    event_title: str
    attendee_id: int
    quantity: int
    unit_price: Decimal
    subtotal: Decimal
    discount: Decimal
    total: Decimal
    coupon_code: str | None
    status: BookingStatus
    payment_status: BookingPaymentStatus
    source: BookingSource
    cancel_reason: str | None
    expires_at: datetime | None
    created_at: datetime
    confirmed_at: datetime | None
    cancelled_at: datetime | None


class AttendeeOut(ORMModel):
    booking_reference: str
    attendee_id: int
    name: str
    email: str
    quantity: int
    status: BookingStatus
    payment_status: BookingPaymentStatus
    total: Decimal
    created_at: datetime


class PaymentCreate(StrictModel):
    """Simulated gateway: pick a test token. Real card data is never accepted."""

    payment_token: Literal["tok_success", "tok_declined", "tok_insufficient_funds"] = Field(
        description="tok_success succeeds; tok_declined and tok_insufficient_funds fail."
    )


class PaymentOut(ORMModel):
    id: int
    booking_reference: str
    transaction_ref: str
    amount: Decimal
    status: PaymentStatus
    failure_reason: str | None
    created_at: datetime


class WaitlistJoin(StrictModel):
    quantity: int = Field(strict=True, ge=1, le=100)


class WaitlistOut(ORMModel):
    id: int
    event_id: int
    attendee_id: int
    quantity: int
    sequence: int
    status: WaitlistStatus
    position: int | None = Field(strict=True, description="1-based place in the queue while waiting, otherwise null")
    booking_reference: str | None
    created_at: datetime

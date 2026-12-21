from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.money import from_cents
from app.database.base import Base, TimestampMixin, enum_column
from app.database.types import UTCDateTime
from app.models.enums import BookingPaymentStatus, BookingSource, BookingStatus, WaitlistStatus

_ACTIVE_SQL = text("status IN ('pending', 'confirmed', 'attended')")
_WAITING_SQL = text("status = 'waiting'")


class Booking(TimestampMixin, Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("discount_cents >= 0 AND discount_cents <= subtotal_cents", name="discount_within_subtotal"),
        CheckConstraint("total_cents = subtotal_cents - discount_cents", name="total_matches"),
        UniqueConstraint("attendee_id", "idempotency_key", name="uq_bookings_attendee_idempotency"),
        # One live booking per attendee per event (blocks duplicate submissions at the DB level).
        Index(
            "uq_bookings_one_active_per_attendee",
            "event_id",
            "attendee_id",
            unique=True,
            sqlite_where=_ACTIVE_SQL,
            postgresql_where=_ACTIVE_SQL,
        ),
        Index("ix_bookings_status_expires", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True, nullable=False)
    attendee_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    event_title: Mapped[str] = mapped_column(String(200), nullable=False)  # snapshot
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)  # snapshot
    subtotal_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    coupon_id: Mapped[int | None] = mapped_column(ForeignKey("coupons.id"))
    coupon_code: Mapped[str | None] = mapped_column(String(40))  # snapshot
    coupon_released: Mapped[bool] = mapped_column(default=False, nullable=False)
    status: Mapped[BookingStatus] = mapped_column(
        enum_column(BookingStatus, "booking_status"), default=BookingStatus.pending, nullable=False
    )
    payment_status: Mapped[BookingPaymentStatus] = mapped_column(
        enum_column(BookingPaymentStatus, "booking_payment_status"),
        default=BookingPaymentStatus.unpaid,
        nullable=False,
    )
    source: Mapped[BookingSource] = mapped_column(
        enum_column(BookingSource, "booking_source"), default=BookingSource.direct, nullable=False
    )
    cancel_reason: Mapped[str | None] = mapped_column(String(30))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    @property
    def unit_price(self) -> Decimal:
        return from_cents(self.unit_price_cents)

    @property
    def subtotal(self) -> Decimal:
        return from_cents(self.subtotal_cents)

    @property
    def discount(self) -> Decimal:
        return from_cents(self.discount_cents)

    @property
    def total(self) -> Decimal:
        return from_cents(self.total_cents)


class WaitlistEntry(TimestampMixin, Base):
    __tablename__ = "waitlist_entries"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        UniqueConstraint("event_id", "sequence", name="uq_waitlist_event_sequence"),
        Index(
            "uq_waitlist_one_waiting_per_attendee",
            "event_id",
            "attendee_id",
            unique=True,
            sqlite_where=_WAITING_SQL,
            postgresql_where=_WAITING_SQL,
        ),
        Index("ix_waitlist_event_status_sequence", "event_id", "status", "sequence"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    attendee_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[WaitlistStatus] = mapped_column(
        enum_column(WaitlistStatus, "waitlist_status"), default=WaitlistStatus.waiting, nullable=False
    )
    booking_reference: Mapped[str | None] = mapped_column(String(20), index=True)

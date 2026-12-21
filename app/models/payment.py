from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.money import from_cents
from app.database.base import Base, TimestampMixin, enum_column
from app.models.enums import PaymentStatus


class Payment(TimestampMixin, Base):
    """A simulated payment. No card data is ever stored; only the outcome of the mock gateway."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="amount_positive"),
        UniqueConstraint("booking_id", "idempotency_key", name="uq_payments_booking_idempotency"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"), index=True, nullable=False)
    booking_reference: Mapped[str] = mapped_column(String(20), index=True, nullable=False)  # snapshot
    payer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    transaction_ref: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[PaymentStatus] = mapped_column(
        enum_column(PaymentStatus, "payment_status"), default=PaymentStatus.pending, nullable=False
    )
    failure_reason: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))

    @property
    def amount(self) -> Decimal:
        return from_cents(self.amount_cents)

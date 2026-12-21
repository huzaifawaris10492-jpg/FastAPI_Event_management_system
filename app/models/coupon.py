from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.money import from_cents
from app.database.base import Base, TimestampMixin, enum_column
from app.database.types import UTCDateTime
from app.models.enums import DiscountType


class Coupon(TimestampMixin, Base):
    __tablename__ = "coupons"
    __table_args__ = (
        CheckConstraint("value > 0", name="value_positive"),
        CheckConstraint("used_count >= 0", name="used_count_non_negative"),
        CheckConstraint("usage_limit IS NULL OR used_count <= usage_limit", name="used_within_limit"),
        CheckConstraint("min_amount_cents >= 0", name="min_amount_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)  # stored upper-case
    discount_type: Mapped[DiscountType] = mapped_column(enum_column(DiscountType, "discount_type"), nullable=False)
    # Whole percent (1-100) for percentage coupons, integer cents for fixed coupons.
    value: Mapped[int] = mapped_column(Integer, nullable=False)
    expiry_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    usage_limit: Mapped[int | None] = mapped_column(Integer)
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    min_amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"), index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    @property
    def amount_value(self) -> Decimal:
        """`value` as shown to clients: percent for percentage coupons, currency for fixed ones."""
        if self.discount_type == DiscountType.fixed:
            return from_cents(self.value)
        return Decimal(self.value)

    @property
    def min_amount(self) -> Decimal:
        return from_cents(self.min_amount_cents)

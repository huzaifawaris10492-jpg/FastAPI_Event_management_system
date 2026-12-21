import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from app.models.enums import DiscountType
from app.schemas.common import MAX_ID, Money, ORMModel, StrictModel, UTCDatetime

_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")


def _normalise_code(value: str) -> str:
    code = value.strip().upper()
    if not _CODE_RE.fullmatch(code):
        raise ValueError("Coupon codes are 3-40 characters: letters, digits, '-' and '_'.")
    return code


CouponCode = Annotated[str, AfterValidator(_normalise_code)]


class CouponCreate(StrictModel):
    code: CouponCode
    discount_type: DiscountType
    value: Decimal = Field(description="Percent (1-100, whole number) or a currency amount for fixed coupons")
    expiry_at: UTCDatetime | None = None
    usage_limit: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    min_amount: Money = Decimal("0.00")
    event_id: int | None = Field(default=None, strict=True, ge=1, le=MAX_ID)
    category_id: int | None = Field(default=None, strict=True, ge=1, le=MAX_ID)
    is_active: bool = True

    @model_validator(mode="after")
    def _value_matches_type(self) -> "CouponCreate":
        if not self.value.is_finite():
            raise ValueError("value must be a finite number.")
        if self.discount_type == DiscountType.percentage:
            if self.value != self.value.to_integral_value() or not (1 <= self.value <= 100):
                raise ValueError("Percentage coupons need a whole number between 1 and 100.")
        else:
            if not (Decimal("0.01") <= self.value <= Decimal("1000000")) or self.value.as_tuple().exponent < -2:
                raise ValueError("Fixed coupons need an amount between 0.01 and 1000000 with at most 2 decimals.")
        return self


class CouponUpdate(StrictModel):
    """Type and value are immutable so past discounts stay explainable."""

    is_active: bool | None = None
    expiry_at: UTCDatetime | None = None
    usage_limit: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    min_amount: Money | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> "CouponUpdate":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null.")
        if "min_amount" in self.model_fields_set and self.min_amount is None:
            raise ValueError("min_amount cannot be null.")
        return self


class CouponOut(ORMModel):
    id: int
    code: str
    discount_type: DiscountType
    value: Decimal = Field(validation_alias="amount_value")
    expiry_at: datetime | None
    usage_limit: int | None
    used_count: int
    min_amount: Decimal
    event_id: int | None
    category_id: int | None
    is_active: bool
    created_at: datetime


class CouponValidateIn(StrictModel):
    code: str = Field(min_length=1, max_length=40)
    event_id: int = Field(strict=True, ge=1, le=MAX_ID)
    quantity: int = Field(strict=True, ge=1, le=100)


class CouponValidateOut(ORMModel):
    code: str
    discount_type: DiscountType
    subtotal: Decimal
    discount: Decimal
    total: Decimal

"""Shared schema building blocks."""

import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Generic, TypeVar

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, EmailStr, Field

T = TypeVar("T")

# Largest id a 32-bit database integer can hold; anything above can never exist (and would overflow SQLite).
MAX_ID = 2_147_483_647


class ORMModel(BaseModel):
    """Response schemas read ORM objects, but only the fields they declare are exposed."""

    model_config = ConfigDict(from_attributes=True)


class StrictModel(BaseModel):
    """Request schemas reject unknown fields (so `role`, `price`, `status`... cannot be smuggled in)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# Request datetimes must carry a UTC offset; they are normalised to UTC.
UTCDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
# Money: at most two decimals, never negative, never absurd. Serialised as a decimal string ("12.50").
Money = Annotated[Decimal, Field(ge=0, le=Decimal("1000000"), max_digits=9, decimal_places=2)]
NormalizedEmail = Annotated[EmailStr, AfterValidator(lambda value: value.strip().lower())]


class Page(ORMModel, Generic[T]):
    items: list[T]
    total: int = Field(strict=True, description="Total number of matching records")
    page: int
    page_size: int
    pages: int


def build_page(items: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": math.ceil(total / page_size) if total else 0,
    }


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
    timestamp: datetime


class MessageOut(BaseModel):
    message: str

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, AnyHttpUrl, Field, model_validator

from app.models.enums import EventStatus
from app.schemas.common import MAX_ID, Money, ORMModel, StrictModel, UTCDatetime

# URLs are validated as http(s) and stored as plain strings.
HttpUrlStr = Annotated[AnyHttpUrl, AfterValidator(str), Field(max_length=500)]
_NULLABLE_ON_UPDATE = {"venue", "city", "online_url", "banner_url"}


def check_location_and_dates(
    *,
    is_online: bool,
    venue: str | None,
    city: str | None,
    online_url: object | None,
    start_at: datetime,
    end_at: datetime,
    registration_deadline: datetime,
) -> None:
    """Cross-field rules shared by create and (merged) update."""
    if end_at <= start_at:
        raise ValueError("end_at must be after start_at.")
    if registration_deadline > start_at:
        raise ValueError("registration_deadline must not be after start_at.")
    if is_online and not online_url:
        raise ValueError("online_url is required for online events.")
    if not is_online and not (venue and city):
        raise ValueError("venue and city are required for in-person events.")


class EventCreate(StrictModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=5000)
    category_id: int = Field(strict=True, ge=1, le=MAX_ID)
    is_online: bool = False
    venue: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    online_url: HttpUrlStr | None = None
    banner_url: HttpUrlStr | None = None
    start_at: UTCDatetime
    end_at: UTCDatetime
    registration_deadline: UTCDatetime
    capacity: int = Field(strict=True, ge=1, le=100_000)
    price: Money = Decimal("0.00")

    @model_validator(mode="after")
    def _cross_field_rules(self) -> "EventCreate":
        check_location_and_dates(
            is_online=self.is_online,
            venue=self.venue,
            city=self.city,
            online_url=self.online_url,
            start_at=self.start_at,
            end_at=self.end_at,
            registration_deadline=self.registration_deadline,
        )
        return self


class EventUpdate(StrictModel):
    """PATCH body: only the fields sent are changed. Status changes use dedicated endpoints."""

    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    category_id: int | None = Field(default=None, strict=True, ge=1, le=MAX_ID)
    is_online: bool | None = None
    venue: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=100)
    online_url: HttpUrlStr | None = None
    banner_url: HttpUrlStr | None = None
    start_at: UTCDatetime | None = None
    end_at: UTCDatetime | None = None
    registration_deadline: UTCDatetime | None = None
    capacity: int | None = Field(default=None, strict=True, ge=1, le=100_000)
    price: Money | None = None

    @model_validator(mode="after")
    def _explicit_nulls_and_empty(self) -> "EventUpdate":
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        for name in self.model_fields_set - _NULLABLE_ON_UPDATE:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class EventOut(ORMModel):
    id: int
    organizer_id: int
    title: str
    description: str
    category_id: int
    is_online: bool
    venue: str | None
    city: str | None
    online_url: str | None
    banner_url: str | None
    start_at: datetime
    end_at: datetime
    registration_deadline: datetime
    capacity: int
    seats_taken: int = Field(strict=True, description="Confirmed seats plus seats held by pending reservations")
    seats_available: int
    sold_out: bool
    price: Decimal
    status: EventStatus
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime


class EventDetailOut(EventOut):
    average_rating: float | None = Field(description="Average of visible reviews, null when there are none")
    review_count: int


class AnnouncementCreate(StrictModel):
    title: str = Field(min_length=3, max_length=150)
    body: str = Field(min_length=1, max_length=5000)


class AnnouncementOut(ORMModel):
    id: int
    event_id: int
    author_id: int
    title: str
    body: str
    created_at: datetime


class CategoryCreate(StrictModel):
    name: str = Field(min_length=2, max_length=100)


class CategoryOut(ORMModel):
    id: int
    name: str
    slug: str

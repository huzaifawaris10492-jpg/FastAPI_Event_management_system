from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel, Page


class BookingMetrics(BaseModel):
    registrations: int = Field(strict=True, description="Bookings created in the period, any status")
    confirmed_seats: int = Field(strict=True, description="Seats in confirmed or attended bookings")
    pending_seats: int
    cancelled_bookings: int
    attended_seats: int
    revenue: Decimal = Field(description="Total of bookings with payment status 'paid' (refunded bookings excluded)")


class EventMetrics(BookingMetrics):
    event_id: int
    title: str
    status: str
    start_at: datetime
    capacity: int


class OrganizerDashboardOut(BaseModel):
    summary: BookingMetrics
    events: Page[EventMetrics]


class StatusTotals(BaseModel):
    count: int
    amount: Decimal


class AdminSummaryOut(BaseModel):
    period_from: datetime | None
    period_to: datetime | None
    users_by_role: dict[str, int]
    inactive_users: int
    events_by_status: dict[str, int]
    bookings_by_status: dict[str, int]
    seats_by_booking_status: dict[str, int]
    payments_by_status: dict[str, StatusTotals]
    net_revenue: Decimal = Field(description="Total of bookings with payment status 'paid'")
    refunded_total: Decimal
    coupon_redemptions: int
    coupon_discount_total: Decimal


class AuditLogOut(ORMModel):
    id: int
    actor_id: int | None
    action: str
    resource_type: str
    resource_id: str | None
    metadata: dict[str, Any] | None = Field(default=None, validation_alias="details")
    created_at: datetime

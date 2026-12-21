"""Enumerations shared by models and schemas."""

from enum import StrEnum


class Role(StrEnum):
    admin = "admin"
    organizer = "organizer"
    attendee = "attendee"


class EventStatus(StrEnum):
    draft = "draft"
    published = "published"
    cancelled = "cancelled"
    completed = "completed"


class BookingStatus(StrEnum):
    pending = "pending"
    confirmed = "confirmed"
    cancelled = "cancelled"
    attended = "attended"


class BookingPaymentStatus(StrEnum):
    """Payment state as seen on the booking."""

    not_required = "not_required"  # free or fully discounted
    unpaid = "unpaid"
    paid = "paid"
    failed = "failed"
    refunded = "refunded"


class BookingSource(StrEnum):
    direct = "direct"
    waitlist = "waitlist"


class PaymentStatus(StrEnum):
    """Status of an individual payment record."""

    pending = "pending"
    successful = "successful"
    failed = "failed"
    refunded = "refunded"


class WaitlistStatus(StrEnum):
    waiting = "waiting"
    promoted = "promoted"  # a seat was reserved for them (see booking_reference)
    left = "left"
    expired = "expired"  # the offered reservation lapsed, or the event was cancelled


class DiscountType(StrEnum):
    percentage = "percentage"
    fixed = "fixed"


class ReviewStatus(StrEnum):
    visible = "visible"
    hidden = "hidden"


class NotificationType(StrEnum):
    booking_confirmed = "booking_confirmed"
    booking_cancelled = "booking_cancelled"
    payment_successful = "payment_successful"
    payment_failed = "payment_failed"
    waitlist_promoted = "waitlist_promoted"
    event_updated = "event_updated"
    event_cancelled = "event_cancelled"
    announcement = "announcement"


# Booking states that hold (or have consumed) seats and block a second booking.
ACTIVE_BOOKING_STATUSES = (BookingStatus.pending, BookingStatus.confirmed, BookingStatus.attended)
# Booking states that can still be cancelled.
CANCELLABLE_BOOKING_STATUSES = (BookingStatus.pending, BookingStatus.confirmed)

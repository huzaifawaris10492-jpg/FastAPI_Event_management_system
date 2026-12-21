"""Import every model so Base.metadata is complete (used by Alembic and tests)."""

from app.models.audit import AuditLog
from app.models.booking import Booking, WaitlistEntry
from app.models.coupon import Coupon
from app.models.event import Announcement, Category, Event
from app.models.notification import Notification
from app.models.payment import Payment
from app.models.review import Review
from app.models.user import PasswordResetToken, RevokedToken, User

__all__ = [
    "Announcement",
    "AuditLog",
    "Booking",
    "Category",
    "Coupon",
    "Event",
    "Notification",
    "PasswordResetToken",
    "Payment",
    "Review",
    "RevokedToken",
    "User",
    "WaitlistEntry",
]

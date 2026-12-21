from datetime import datetime

from app.models.enums import NotificationType
from app.schemas.common import ORMModel


class NotificationOut(ORMModel):
    id: int
    type: NotificationType
    message: str
    resource_id: str | None
    is_read: bool
    read_at: datetime | None
    created_at: datetime

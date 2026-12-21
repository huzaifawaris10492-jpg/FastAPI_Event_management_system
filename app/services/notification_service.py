from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import NotFound
from app.database.session import transaction
from app.models import Notification, User
from app.models.enums import NotificationType
from app.repositories import notifications as repo
from app.tasks.notifications import NotificationDraft, queue_draft


def notify(
    session: AsyncSession,
    recipient_id: int,
    type_: NotificationType,
    message: str,
    resource_id: object | None = None,
) -> None:
    """Queue a notification; it is stored and e-mailed only after the current transaction commits."""
    queue_draft(
        session.sync_session,
        NotificationDraft(
            recipient_id=recipient_id,
            type=type_,
            message=message[:500],
            resource_id=None if resource_id is None else str(resource_id),
        ),
    )


async def list_notifications(
    session: AsyncSession, user: User, *, unread_only: bool, offset: int, limit: int
) -> tuple[list[Notification], int]:
    return await repo.list_for_user(session, user.id, unread_only=unread_only, offset=offset, limit=limit)


async def mark_read(session: AsyncSession, user: User, notification_id: int) -> Notification:
    notification = await repo.get_owned(session, user.id, notification_id)
    if notification is None:
        raise NotFound("Notification not found.")
    if notification.read_at is None:  # idempotent: re-reading keeps the first read time
        async with transaction(session):
            notification.read_at = utcnow()
    return notification


async def mark_all_read(session: AsyncSession, user: User) -> int:
    async with transaction(session):
        return await repo.mark_all_read(session, user.id, utcnow())

"""Post-commit notification delivery.

Services queue notification *drafts* on the session. Only after the surrounding
transaction has committed are the drafts written (in their own session) and
mock-emailed by a background task, so a notification failure can never corrupt or
roll back a booking, payment or capacity change.
"""

import asyncio
import logging
from dataclasses import dataclass

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.database.session import get_sessionmaker
from app.models import Notification, User
from app.models.enums import NotificationType
from app.tasks.email import send_email

logger = logging.getLogger(__name__)

_DRAFTS_KEY = "notification_drafts"
_pending: set[asyncio.Task[None]] = set()


@dataclass(frozen=True)
class NotificationDraft:
    recipient_id: int
    type: NotificationType
    message: str
    resource_id: str | None = None


async def deliver_notifications(drafts: list[NotificationDraft]) -> None:
    """Persist in-app notifications and send mock e-mails. Never raises."""
    try:
        async with get_sessionmaker()() as session:
            session.add_all(
                Notification(recipient_id=d.recipient_id, type=d.type, message=d.message, resource_id=d.resource_id)
                for d in drafts
            )
            await session.commit()
            recipient_ids = {d.recipient_id for d in drafts}
            rows = await session.execute(select(User.id, User.email).where(User.id.in_(recipient_ids)))
            emails = {user_id: email for user_id, email in rows.all()}
    except Exception:
        logger.exception("Could not store %d notification(s); the originating action is unaffected", len(drafts))
        return
    for draft in drafts:
        email_address = emails.get(draft.recipient_id)
        if email_address is None:
            continue
        try:
            await send_email(email_address, f"[Events] {draft.type.value.replace('_', ' ').title()}", draft.message)
        except Exception:
            logger.exception("Could not send e-mail for notification type %s", draft.type.value)


def _schedule(drafts: list[NotificationDraft]) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("No running event loop; dropping %d notification(s)", len(drafts))
        return
    task = loop.create_task(deliver_notifications(drafts))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def drain_pending() -> None:
    """Wait for in-flight deliveries (graceful shutdown and tests)."""
    while _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)


def _after_commit(session: Session) -> None:
    drafts = session.info.pop(_DRAFTS_KEY, None)
    if drafts:
        _schedule(drafts)


def _after_rollback(session: Session) -> None:
    session.info.pop(_DRAFTS_KEY, None)  # a rolled-back action must not notify anyone


def register_hooks() -> None:
    if not event.contains(Session, "after_commit", _after_commit):
        event.listen(Session, "after_commit", _after_commit)
        event.listen(Session, "after_rollback", _after_rollback)


def queue_draft(session: Session, draft: NotificationDraft) -> None:
    session.info.setdefault(_DRAFTS_KEY, []).append(draft)


register_hooks()

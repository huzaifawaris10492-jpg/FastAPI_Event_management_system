from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequest, Forbidden
from app.models import User
from app.models.enums import Role
from app.repositories import reports as repo


def check_period(date_from: datetime | None, date_to: datetime | None) -> None:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise BadRequest("date_from must not be after date_to.", code="invalid_date_range")


async def organizer_dashboard(
    session: AsyncSession,
    user: User,
    *,
    organizer_id: int | None,
    date_from: datetime | None,
    date_to: datetime | None,
    offset: int,
    limit: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """Organizers see only their own events; admins may pick an organizer or see everything."""
    check_period(date_from, date_to)
    if user.role == Role.admin:
        scope = organizer_id
    else:
        if organizer_id is not None and organizer_id != user.id:
            raise Forbidden("You can only view your own dashboard.", code="not_event_owner")
        scope = user.id
    summary = await repo.dashboard_summary(session, organizer_id=scope, date_from=date_from, date_to=date_to)
    events, total = await repo.dashboard_events(
        session, organizer_id=scope, date_from=date_from, date_to=date_to, offset=offset, limit=limit
    )
    return summary, events, total


async def admin_summary(
    session: AsyncSession, *, date_from: datetime | None, date_to: datetime | None
) -> dict[str, Any]:
    check_period(date_from, date_to)
    result = await repo.admin_summary(session, date_from=date_from, date_to=date_to)
    return {"period_from": date_from, "period_to": date_to, **result}

"""Event lifecycle, ownership rules and discovery."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import BadRequest, Conflict, Forbidden, NotFound
from app.core.money import to_cents
from app.database.session import transaction
from app.models import Announcement, Category, Event, User
from app.models.enums import EventStatus, NotificationType, Role
from app.repositories import bookings as bookings_repo
from app.repositories import events as repo
from app.repositories import reviews as reviews_repo
from app.repositories.common import count_rows
from app.schemas.event import AnnouncementCreate, EventCreate, EventUpdate, check_location_and_dates
from app.services import audit_service, booking_service
from app.services.notification_service import notify

_EDITABLE = (EventStatus.draft, EventStatus.published)
# Changes attendees must hear about.
_ATTENDEE_VISIBLE_FIELDS = {"start_at", "end_at", "venue", "city", "is_online", "online_url", "title"}


async def _require_category(session: AsyncSession, category_id: int) -> None:
    if await session.get(Category, category_id) is None:
        raise BadRequest("The category does not exist.", code="category_not_found")


async def get_visible_event(session: AsyncSession, event_id: int, viewer: User | None) -> Event:
    """Drafts are visible only to their organizer and admins (404 for everyone else)."""
    event = await repo.get_by_id(session, event_id)
    if event is None:
        raise NotFound("Event not found.")
    if event.status == EventStatus.draft and not (
        viewer is not None and (viewer.role == Role.admin or viewer.id == event.organizer_id)
    ):
        raise NotFound("Event not found.")
    return event


async def get_managed_event(session: AsyncSession, user: User, event_id: int, *, fresh: bool = False) -> Event:
    """Load an event the user may manage: its organizer or an admin."""
    event = await repo.get_by_id(session, event_id, fresh=fresh)
    if event is None:
        raise NotFound("Event not found.")
    if user.role == Role.admin or event.organizer_id == user.id:
        return event
    if event.status == EventStatus.draft:
        raise NotFound("Event not found.")  # do not reveal other organizers' drafts
    raise Forbidden("You do not manage this event.", code="not_event_owner")


async def create_event(session: AsyncSession, user: User, data: EventCreate) -> Event:
    now = utcnow()
    if data.start_at <= now:
        raise BadRequest("start_at must be in the future.", code="event_in_past")
    await _require_category(session, data.category_id)
    event = Event(
        organizer_id=user.id,
        category_id=data.category_id,
        title=data.title,
        description=data.description,
        is_online=data.is_online,
        venue=data.venue,
        city=data.city,
        online_url=data.online_url,
        banner_url=data.banner_url,
        start_at=data.start_at,
        end_at=data.end_at,
        registration_deadline=data.registration_deadline,
        capacity=data.capacity,
        price_cents=to_cents(data.price),
        status=EventStatus.draft,
    )
    async with transaction(session):
        session.add(event)
        await session.flush()
        audit_service.record(
            session, actor_id=user.id, action="event.create", resource_type="event", resource_id=event.id
        )
    return event


async def update_event(session: AsyncSession, user: User, event_id: int, data: EventUpdate) -> Event:
    event = await get_managed_event(session, user, event_id, fresh=True)
    if event.status not in _EDITABLE:
        raise Conflict(f"A {event.status.value} event cannot be edited.", code="event_not_editable")
    changes: dict[str, Any] = data.model_dump(exclude_unset=True)
    if "price" in changes:
        changes["price_cents"] = to_cents(changes.pop("price"))

    if "category_id" in changes:
        await _require_category(session, changes["category_id"])
    # Re-check the cross-field rules on the merged result.
    merged = {
        name: changes.get(name, getattr(event, name))
        for name in ("is_online", "venue", "city", "online_url", "start_at", "end_at", "registration_deadline")
    }
    try:
        check_location_and_dates(**merged)
    except ValueError as exc:
        raise BadRequest(str(exc), code="invalid_event") from exc
    schedule_changed = {"start_at", "end_at", "registration_deadline"} & changes.keys()
    if schedule_changed and merged["start_at"] <= utcnow():
        raise BadRequest("start_at must be in the future.", code="event_in_past")

    price_changed = "price_cents" in changes and changes["price_cents"] != event.price_cents
    if price_changed and await bookings_repo.active_booking_count(session, event.id) > 0:
        raise Conflict("The price cannot change once bookings exist.", code="price_locked")

    notify_fields = sorted(_ATTENDEE_VISIBLE_FIELDS & changes.keys())
    capacity = changes.pop("capacity", None)
    capacity_grew = False
    async with transaction(session):
        if capacity is not None and capacity != event.capacity:
            old_capacity = event.capacity
            if not await repo.set_capacity(session, event.id, capacity):
                raise Conflict(
                    "Capacity cannot be lower than the seats already confirmed or held.",
                    code="capacity_below_booked_seats",
                )
            capacity_grew = capacity > old_capacity
            await session.refresh(event)
        for field, value in changes.items():
            setattr(event, field, value)
        audit_service.record(
            session,
            actor_id=user.id,
            action="event.update",
            resource_type="event",
            resource_id=event.id,
            details={"fields": sorted(set(changes) | ({"capacity"} if capacity is not None else set()))},
        )
        if notify_fields and event.status == EventStatus.published:
            for attendee_id in await bookings_repo.active_attendee_ids(session, event.id):
                notify(
                    session,
                    attendee_id,
                    NotificationType.event_updated,
                    f"'{event.title}' was updated ({', '.join(notify_fields)}). Please review the details.",
                    event.id,
                )
        if capacity_grew and event.status == EventStatus.published:
            await booking_service.promote_waitlist(session, event.id)
    await session.refresh(event)
    return event


async def publish_event(session: AsyncSession, user: User, event_id: int) -> Event:
    event = await get_managed_event(session, user, event_id, fresh=True)
    if event.start_at <= utcnow():
        raise Conflict("An event that has already started cannot be published.", code="event_in_past")
    async with transaction(session):
        if not await repo.transition_status(
            session, event.id, (EventStatus.draft,), status=EventStatus.published, published_at=utcnow()
        ):
            raise Conflict("Only draft events can be published.", code="invalid_event_state")
        audit_service.record(
            session, actor_id=user.id, action="event.publish", resource_type="event", resource_id=event.id
        )
    await session.refresh(event)
    return event


async def cancel_event(session: AsyncSession, user: User, event_id: int) -> Event:
    event = await get_managed_event(session, user, event_id, fresh=True)
    was_published = event.status == EventStatus.published
    now = utcnow()
    async with transaction(session):
        if not await repo.transition_status(session, event.id, _EDITABLE, status=EventStatus.cancelled):
            raise Conflict("Only draft or published events can be cancelled.", code="invalid_event_state")
        cancelled = 0
        if was_published:
            cancelled = await booking_service.cancel_all_for_event(session, event, now)
        audit_service.record(
            session,
            actor_id=user.id,
            action="event.cancel",
            resource_type="event",
            resource_id=event.id,
            details={"bookings_cancelled": cancelled},
        )
    await session.refresh(event)
    return event


async def complete_event(session: AsyncSession, user: User, event_id: int) -> Event:
    event = await get_managed_event(session, user, event_id, fresh=True)
    if utcnow() < event.end_at:
        raise Conflict("An event can only be completed after it has ended.", code="event_not_ended")
    async with transaction(session):
        if not await repo.transition_status(session, event.id, (EventStatus.published,), status=EventStatus.completed):
            raise Conflict("Only published events can be completed.", code="invalid_event_state")
        audit_service.record(
            session, actor_id=user.id, action="event.complete", resource_type="event", resource_id=event.id
        )
    await session.refresh(event)
    return event


# --- discovery --------------------------------------------------------------------------------


async def search_public(
    session: AsyncSession, filters: repo.EventFilters, *, sort: str, descending: bool, offset: int, limit: int
) -> tuple[list[Event], int]:
    published_only = repo.EventFilters(**{**filters.__dict__, "status": EventStatus.published, "organizer_id": None})
    return await repo.search(session, published_only, sort=sort, descending=descending, offset=offset, limit=limit)


async def search_managed(
    session: AsyncSession,
    user: User,
    filters: repo.EventFilters,
    *,
    sort: str,
    descending: bool,
    offset: int,
    limit: int,
    all_organizers: bool = False,
) -> tuple[list[Event], int]:
    """Own events in every status (organizer), or all events for admins."""
    organizer_id = None if (all_organizers and user.role == Role.admin) else user.id
    scoped = repo.EventFilters(**{**filters.__dict__, "organizer_id": organizer_id})
    return await repo.search(session, scoped, sort=sort, descending=descending, offset=offset, limit=limit)


async def event_detail(session: AsyncSession, event_id: int, viewer: User | None) -> dict[str, Any]:
    event = await get_visible_event(session, event_id, viewer)
    average, count = await reviews_repo.rating_summary(session, event.id)
    return {
        **{c.key: getattr(event, c.key) for c in Event.__table__.columns},
        "price": event.price,
        "seats_available": event.seats_available,
        "sold_out": event.sold_out,
        "average_rating": average,
        "review_count": count,
    }


# --- announcements ----------------------------------------------------------------------------


async def create_announcement(
    session: AsyncSession, user: User, event_id: int, data: AnnouncementCreate
) -> Announcement:
    event = await get_managed_event(session, user, event_id)
    if event.status != EventStatus.published:
        raise Conflict("Announcements can only be posted on published events.", code="invalid_event_state")
    announcement = Announcement(event_id=event.id, author_id=user.id, title=data.title, body=data.body)
    async with transaction(session):
        session.add(announcement)
        await session.flush()
        for attendee_id in await bookings_repo.active_attendee_ids(session, event.id):
            notify(
                session,
                attendee_id,
                NotificationType.announcement,
                f"New announcement for '{event.title}': {data.title}",
                event.id,
            )
    return announcement


async def list_announcements(
    session: AsyncSession, event_id: int, viewer: User | None, *, offset: int, limit: int
) -> tuple[list[Announcement], int]:
    event = await get_visible_event(session, event_id, viewer)
    stmt = select(Announcement).where(Announcement.event_id == event.id)
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(Announcement.id.desc()).offset(offset).limit(limit))
    return list(rows.scalars()), total


async def list_attendees(
    session: AsyncSession, user: User, event_id: int, *, status: Any, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    event = await get_managed_event(session, user, event_id)
    return await bookings_repo.list_attendees(session, event.id, status=status, offset=offset, limit=limit)

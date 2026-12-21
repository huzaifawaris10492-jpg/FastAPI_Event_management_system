from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.exceptions import BadRequest, Conflict, NotFound
from app.database.session import transaction
from app.models import User, WaitlistEntry
from app.models.enums import EventStatus, WaitlistStatus
from app.repositories import bookings as repo
from app.repositories import events as events_repo
from app.services import booking_service


async def _entry_out(session: AsyncSession, entry: WaitlistEntry) -> dict:
    position = await repo.waitlist_position(session, entry) if entry.status == WaitlistStatus.waiting else None
    return {
        "id": entry.id,
        "event_id": entry.event_id,
        "attendee_id": entry.attendee_id,
        "quantity": entry.quantity,
        "sequence": entry.sequence,
        "status": entry.status,
        "position": position,
        "booking_reference": entry.booking_reference,
        "created_at": entry.created_at,
    }


async def join(session: AsyncSession, user: User, event_id: int, quantity: int) -> dict:
    settings = get_settings()
    if quantity > settings.max_seats_per_booking:
        raise BadRequest(f"At most {settings.max_seats_per_booking} seats can be requested.", code="quantity_too_large")
    await booking_service.expire_pending(session, event_id=event_id)
    try:
        async with transaction(session):
            event = await events_repo.get_by_id(session, event_id, fresh=True)
            if event is None or event.status == EventStatus.draft:
                raise NotFound("Event not found.")
            if event.status != EventStatus.published:
                raise Conflict("This event is not open for booking.", code="event_not_open")
            if utcnow() > event.registration_deadline:
                raise Conflict("Registration for this event has closed.", code="registration_closed")
            if event.seats_available >= quantity:
                raise Conflict(
                    "Seats are available: book directly instead of joining the waitlist.", code="seats_available"
                )
            if await repo.get_active_for_attendee(session, event_id, user.id) is not None:
                raise Conflict("You already have an active booking for this event.", code="duplicate_booking")
            if await repo.get_waiting_entry(session, event_id, user.id) is not None:
                raise Conflict("You are already on the waitlist for this event.", code="already_waitlisted")
            sequence = await events_repo.next_waitlist_sequence(session, event_id)
            entry = WaitlistEntry(event_id=event_id, attendee_id=user.id, quantity=quantity, sequence=sequence)
            session.add(entry)
            await session.flush()
    except IntegrityError as exc:
        raise Conflict("You are already on the waitlist for this event.", code="already_waitlisted") from exc
    return await _entry_out(session, entry)


async def leave(session: AsyncSession, user: User, event_id: int) -> None:
    entry = await repo.get_waiting_entry(session, event_id, user.id)
    if entry is None:
        raise NotFound("You are not on the waitlist for this event.")
    async with transaction(session):
        if not await repo.set_waitlist_status(
            session, entry.id, from_status=WaitlistStatus.waiting, to_status=WaitlistStatus.left
        ):
            raise Conflict("Your waitlist entry has already changed.", code="waitlist_state_changed")


async def my_entry(session: AsyncSession, user: User, event_id: int) -> dict:
    entry = await repo.latest_waitlist_entry(session, event_id, user.id)
    if entry is None:
        raise NotFound("You are not on the waitlist for this event.")
    return await _entry_out(session, entry)


async def list_entries(session: AsyncSession, event_id: int, *, offset: int, limit: int) -> tuple[list[dict], int]:
    entries, total = await repo.list_waitlist(session, event_id, offset=offset, limit=limit)
    return [await _entry_out(session, e) for e in entries], total

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.exceptions import BadRequest
from app.core.money import to_cents
from app.dependencies.auth import AttendeeUser, OptionalUser, OrganizerUser, SessionDep
from app.dependencies.common import (
    IdempotencyKey,
    IdPath,
    Pagination,
    as_utc,
    get_pagination,
    reject_unknown_query_params,
)
from app.models.enums import BookingStatus
from app.repositories.events import EventFilters
from app.schemas.booking import AttendeeOut, BookingCreate, BookingOut, WaitlistJoin, WaitlistOut
from app.schemas.common import MAX_ID, Page, build_page
from app.schemas.event import (
    AnnouncementCreate,
    AnnouncementOut,
    EventCreate,
    EventDetailOut,
    EventOut,
    EventUpdate,
)
from app.schemas.review import ReviewCreate, ReviewOut, ReviewPage, ReviewUpdate
from app.services import booking_service, event_service, review_service, waitlist_service

router = APIRouter(prefix="/events", tags=["Events"])
PageParams = Annotated[Pagination, Depends(get_pagination)]
_strict = Depends(reject_unknown_query_params)


def build_filters(
    q: Annotated[str | None, Query(min_length=1, max_length=100, description="Search title and description")] = None,
    category_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    category: Annotated[str | None, Query(max_length=120, description="Category slug")] = None,
    start_from: Annotated[datetime | None, Query(description="Events starting at/after (naive = UTC)")] = None,
    start_to: Annotated[datetime | None, Query(description="Events starting at/before (naive = UTC)")] = None,
    city: Annotated[str | None, Query(max_length=100)] = None,
    venue: Annotated[str | None, Query(max_length=200)] = None,
    min_price: Annotated[Decimal | None, Query(ge=0, max_digits=9, decimal_places=2)] = None,
    max_price: Annotated[Decimal | None, Query(ge=0, max_digits=9, decimal_places=2)] = None,
    available_only: Annotated[bool, Query(description="Only events with free seats")] = False,
) -> EventFilters:
    start_from, start_to = as_utc(start_from), as_utc(start_to)
    if start_from and start_to and start_from > start_to:
        raise BadRequest("start_from must not be after start_to.", code="invalid_date_range")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise BadRequest("min_price must not exceed max_price.", code="invalid_price_range")
    return EventFilters(
        q=q,
        category_id=category_id,
        category_slug=category,
        start_from=start_from,
        start_to=start_to,
        city=city,
        venue=venue,
        min_price_cents=to_cents(min_price) if min_price is not None else None,
        max_price_cents=to_cents(max_price) if max_price is not None else None,
        available_only=available_only,
    )


FiltersDep = Annotated[EventFilters, Depends(build_filters)]
SortBy = Annotated[Literal["start_at", "price", "published_at"], Query(description="Sort field")]
Order = Annotated[Literal["asc", "desc"], Query()]


@router.get("", response_model=Page[EventOut], dependencies=[_strict])
async def list_events(
    session: SessionDep,
    filters: FiltersDep,
    page: PageParams,
    sort: SortBy = "start_at",
    order: Order = "asc",
) -> dict:
    """Public discovery: **published** events only. Filtering, sorting and pagination run in the database."""
    items, total = await event_service.search_public(
        session, filters, sort=sort, descending=order == "desc", offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


@router.post("", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(data: EventCreate, user: OrganizerUser, session: SessionDep) -> object:
    """Create a **draft** event (organizers and admins)."""
    return await event_service.create_event(session, user, data)


@router.get("/{event_id}", response_model=EventDetailOut)
async def get_event(event_id: IdPath, session: SessionDep, viewer: OptionalUser) -> dict:
    """Event details with seat availability and rating summary. Drafts are visible only to their organizer/admins."""
    return await event_service.event_detail(session, event_id, viewer)


@router.patch("/{event_id}", response_model=EventOut)
async def update_event(event_id: IdPath, data: EventUpdate, user: OrganizerUser, session: SessionDep) -> object:
    return await event_service.update_event(session, user, event_id, data)


@router.post("/{event_id}/publish", response_model=EventOut)
async def publish_event(event_id: IdPath, user: OrganizerUser, session: SessionDep) -> object:
    return await event_service.publish_event(session, user, event_id)


@router.post("/{event_id}/cancel", response_model=EventOut)
async def cancel_event(event_id: IdPath, user: OrganizerUser, session: SessionDep) -> object:
    """Cancel the event: open bookings are cancelled (paid ones refunded) and attendees notified."""
    return await event_service.cancel_event(session, user, event_id)


@router.post("/{event_id}/complete", response_model=EventOut)
async def complete_event(event_id: IdPath, user: OrganizerUser, session: SessionDep) -> object:
    return await event_service.complete_event(session, user, event_id)


# --- announcements ----------------------------------------------------------------------------


@router.post("/{event_id}/announcements", response_model=AnnouncementOut, status_code=status.HTTP_201_CREATED)
async def create_announcement(
    event_id: IdPath, data: AnnouncementCreate, user: OrganizerUser, session: SessionDep
) -> object:
    return await event_service.create_announcement(session, user, event_id, data)


@router.get("/{event_id}/announcements", response_model=Page[AnnouncementOut], dependencies=[_strict])
async def list_announcements(event_id: IdPath, session: SessionDep, viewer: OptionalUser, page: PageParams) -> dict:
    items, total = await event_service.list_announcements(
        session, event_id, viewer, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


# --- attendees --------------------------------------------------------------------------------


@router.get("/{event_id}/attendees", response_model=Page[AttendeeOut], dependencies=[_strict])
async def list_attendees(
    event_id: IdPath,
    user: OrganizerUser,
    session: SessionDep,
    page: PageParams,
    status: Annotated[BookingStatus | None, Query()] = None,
) -> dict:
    """Attendee list for the event's organizer (or an admin)."""
    items, total = await event_service.list_attendees(
        session, user, event_id, status=status, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


# --- bookings & waitlist ----------------------------------------------------------------------


@router.post(
    "/{event_id}/bookings",
    response_model=BookingOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Idempotent replay: the original booking is returned"}},
)
async def create_booking(
    event_id: IdPath,
    data: BookingCreate,
    user: AttendeeUser,
    session: SessionDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> object:
    """Book seats. Totals are computed on the server; free events confirm immediately,
    paid ones stay **pending** until a simulated payment succeeds (or the hold expires)."""
    booking, created = await booking_service.create_booking(
        session, user, event_id, data.quantity, data.coupon_code, idempotency_key
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return booking


@router.post("/{event_id}/waitlist", response_model=WaitlistOut, status_code=status.HTTP_201_CREATED)
async def join_waitlist(event_id: IdPath, data: WaitlistJoin, user: AttendeeUser, session: SessionDep) -> dict:
    """Join the ordered waitlist of a full event."""
    return await waitlist_service.join(session, user, event_id, data.quantity)


@router.get("/{event_id}/waitlist/me", response_model=WaitlistOut)
async def my_waitlist_entry(event_id: IdPath, user: AttendeeUser, session: SessionDep) -> dict:
    return await waitlist_service.my_entry(session, user, event_id)


@router.delete("/{event_id}/waitlist", status_code=status.HTTP_204_NO_CONTENT)
async def leave_waitlist(event_id: IdPath, user: AttendeeUser, session: SessionDep) -> None:
    await waitlist_service.leave(session, user, event_id)


@router.get("/{event_id}/waitlist", response_model=Page[WaitlistOut], dependencies=[_strict])
async def list_waitlist(event_id: IdPath, user: OrganizerUser, session: SessionDep, page: PageParams) -> dict:
    event = await event_service.get_managed_event(session, user, event_id)
    items, total = await waitlist_service.list_entries(session, event.id, offset=page.offset, limit=page.page_size)
    return build_page(items, total, page.page, page.page_size)


# --- reviews ----------------------------------------------------------------------------------


@router.post("/{event_id}/reviews", response_model=ReviewOut, status_code=status.HTTP_201_CREATED)
async def create_review(event_id: IdPath, data: ReviewCreate, user: AttendeeUser, session: SessionDep) -> object:
    """Only attendees (checked in) of a finished event can review it, once."""
    return await review_service.create_review(session, user, event_id, data)


@router.put("/{event_id}/reviews/me", response_model=ReviewOut)
async def update_my_review(event_id: IdPath, data: ReviewUpdate, user: AttendeeUser, session: SessionDep) -> object:
    return await review_service.update_review(session, user, event_id, data)


@router.get("/{event_id}/reviews", response_model=ReviewPage, dependencies=[_strict])
async def list_reviews(event_id: IdPath, session: SessionDep, viewer: OptionalUser, page: PageParams) -> dict:
    """Visible reviews with the average rating and review count."""
    result = await review_service.list_event_reviews(
        session, event_id, viewer, offset=page.offset, limit=page.page_size
    )
    return {
        **build_page(result["items"], result["total"], page.page, page.page_size),
        "average_rating": result["average_rating"],
        "review_count": result["review_count"],
    }

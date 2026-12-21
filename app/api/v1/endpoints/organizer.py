from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.endpoints.events import FiltersDep, Order, SortBy
from app.dependencies.auth import OrganizerUser, SessionDep
from app.dependencies.common import Pagination, as_utc, get_pagination, reject_unknown_query_params
from app.models.enums import EventStatus
from app.schemas.common import MAX_ID, Page, build_page
from app.schemas.event import EventOut
from app.schemas.report import OrganizerDashboardOut
from app.services import event_service, report_service

router = APIRouter(prefix="/organizer", tags=["Organizer"])
_strict = Depends(reject_unknown_query_params)


@router.get("/dashboard", response_model=OrganizerDashboardOut, dependencies=[_strict])
async def dashboard(
    user: OrganizerUser,
    session: SessionDep,
    page: Annotated[Pagination, Depends(get_pagination)],
    date_from: Annotated[datetime | None, Query(description="Bookings created at/after (naive = UTC)")] = None,
    date_to: Annotated[datetime | None, Query(description="Bookings created at/before (naive = UTC)")] = None,
    organizer_id: Annotated[
        int | None, Query(ge=1, le=MAX_ID, description="Admins only: restrict to one organizer")
    ] = None,
) -> dict:
    """Registrations, seats, cancellations, attendance and revenue for the caller's events."""
    summary, events, total = await report_service.organizer_dashboard(
        session,
        user,
        organizer_id=organizer_id,
        date_from=as_utc(date_from),
        date_to=as_utc(date_to),
        offset=page.offset,
        limit=page.page_size,
    )
    return {"summary": summary, "events": build_page(events, total, page.page, page.page_size)}


@router.get("/events", response_model=Page[EventOut], dependencies=[_strict])
async def my_events(
    user: OrganizerUser,
    session: SessionDep,
    filters: FiltersDep,
    page: Annotated[Pagination, Depends(get_pagination)],
    status: Annotated[EventStatus | None, Query()] = None,
    sort: SortBy = "start_at",
    order: Order = "desc",
) -> dict:
    """The caller's own events in every status (drafts included)."""
    filters = type(filters)(**{**filters.__dict__, "status": status})
    items, total = await event_service.search_managed(
        session, user, filters, sort=sort, descending=order == "desc", offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)

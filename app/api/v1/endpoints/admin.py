from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.endpoints.events import FiltersDep, Order, SortBy
from app.dependencies.auth import AdminUser, SessionDep
from app.dependencies.common import IdPath, Pagination, as_utc, get_pagination, reject_unknown_query_params
from app.models.enums import EventStatus, ReviewStatus, Role
from app.repositories import reports as reports_repo
from app.repositories import reviews as reviews_repo
from app.repositories import users as users_repo
from app.schemas.common import MAX_ID, Page, build_page
from app.schemas.event import EventOut
from app.schemas.report import AdminSummaryOut, AuditLogOut
from app.schemas.review import ReviewModerate, ReviewOut
from app.schemas.user import AdminUserUpdate, UserOut
from app.services import event_service, report_service, review_service, user_service

router = APIRouter(prefix="/admin", tags=["Administration"])
_strict = Depends(reject_unknown_query_params)
PageParams = Annotated[Pagination, Depends(get_pagination)]


@router.get("/reports/summary", response_model=AdminSummaryOut, dependencies=[_strict])
async def summary(
    admin: AdminUser,
    session: SessionDep,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> dict:
    """Platform booking, payment, revenue and coupon summary for an optional period."""
    return await report_service.admin_summary(session, date_from=as_utc(date_from), date_to=as_utc(date_to))


@router.get("/users", response_model=Page[UserOut], dependencies=[_strict])
async def list_users(
    admin: AdminUser,
    session: SessionDep,
    page: PageParams,
    role: Annotated[Role | None, Query()] = None,
    is_active: Annotated[bool | None, Query()] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> dict:
    items, total = await users_repo.list_users(
        session, role=role, is_active=is_active, q=q, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


@router.get("/users/{user_id}", response_model=UserOut)
async def get_user(user_id: IdPath, admin: AdminUser, session: SessionDep) -> object:
    return await user_service.get_user(session, user_id)


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(user_id: IdPath, data: AdminUserUpdate, admin: AdminUser, session: SessionDep) -> object:
    """Change a user's role and/or activate/deactivate the account."""
    return await user_service.admin_update_user(session, admin, user_id, data)


@router.get("/events", response_model=Page[EventOut], dependencies=[_strict])
async def list_all_events(
    admin: AdminUser,
    session: SessionDep,
    filters: FiltersDep,
    page: PageParams,
    status: Annotated[EventStatus | None, Query()] = None,
    sort: SortBy = "start_at",
    order: Order = "desc",
) -> dict:
    """Event moderation view: every event in every status."""
    filters = type(filters)(**{**filters.__dict__, "status": status})
    items, total = await event_service.search_managed(
        session,
        admin,
        filters,
        sort=sort,
        descending=order == "desc",
        offset=page.offset,
        limit=page.page_size,
        all_organizers=True,
    )
    return build_page(items, total, page.page, page.page_size)


@router.get("/audit-logs", response_model=Page[AuditLogOut], dependencies=[_strict])
async def audit_logs(
    admin: AdminUser,
    session: SessionDep,
    page: PageParams,
    actor_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    action: Annotated[str | None, Query(max_length=60)] = None,
    resource_type: Annotated[str | None, Query(max_length=40)] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
) -> dict:
    report_service.check_period(as_utc(date_from), as_utc(date_to))
    items, total = await reports_repo.list_audit_logs(
        session,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        date_from=as_utc(date_from),
        date_to=as_utc(date_to),
        offset=page.offset,
        limit=page.page_size,
    )
    return build_page(items, total, page.page, page.page_size)


@router.get("/reviews", response_model=Page[ReviewOut], dependencies=[_strict])
async def list_reviews(
    admin: AdminUser,
    session: SessionDep,
    page: PageParams,
    event_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    status: Annotated[ReviewStatus | None, Query()] = None,
) -> dict:
    items, total = await reviews_repo.list_reviews(
        session, event_id=event_id, status=status, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


@router.patch("/reviews/{review_id}", response_model=ReviewOut)
async def moderate_review(review_id: IdPath, data: ReviewModerate, admin: AdminUser, session: SessionDep) -> object:
    """Hide or restore a review."""
    return await review_service.moderate_review(session, admin, review_id, data.status)

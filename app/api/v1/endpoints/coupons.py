from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.core.clock import utcnow
from app.core.exceptions import NotFound
from app.core.money import from_cents
from app.core.rate_limit import rate_limit
from app.dependencies.auth import AdminUser, CurrentUser, SessionDep
from app.dependencies.common import IdPath, Pagination, get_pagination, reject_unknown_query_params
from app.repositories import coupons as repo
from app.repositories import events as events_repo
from app.schemas.common import Page, build_page
from app.schemas.coupon import CouponCreate, CouponOut, CouponUpdate, CouponValidateIn, CouponValidateOut
from app.services import coupon_service

router = APIRouter(prefix="/coupons", tags=["Coupons"])


@router.post(
    "/validate",
    response_model=CouponValidateOut,
    dependencies=[Depends(rate_limit("coupon", "rate_limit_coupon_per_window"))],
)
async def validate_coupon(data: CouponValidateIn, user: CurrentUser, session: SessionDep) -> dict:
    """Check a coupon against an event and quantity and preview the discount. Nothing is consumed."""
    event = await events_repo.get_by_id(session, data.event_id)
    if event is None or event.status.value == "draft":
        raise NotFound("Event not found.")
    subtotal = event.price_cents * data.quantity
    coupon = await coupon_service.get_eligible_coupon(session, data.code, event, subtotal, utcnow())
    discount = coupon_service.compute_discount(coupon, subtotal)
    return {
        "code": coupon.code,
        "discount_type": coupon.discount_type,
        "subtotal": from_cents(subtotal),
        "discount": from_cents(discount),
        "total": from_cents(subtotal - discount),
    }


@router.post("", response_model=CouponOut, status_code=status.HTTP_201_CREATED)
async def create_coupon(data: CouponCreate, admin: AdminUser, session: SessionDep) -> object:
    return await coupon_service.create_coupon(session, admin, data)


@router.get("", response_model=Page[CouponOut], dependencies=[Depends(reject_unknown_query_params)])
async def list_coupons(
    admin: AdminUser,
    session: SessionDep,
    page: Annotated[Pagination, Depends(get_pagination)],
    is_active: Annotated[bool | None, Query()] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=40)] = None,
) -> dict:
    items, total = await repo.list_coupons(session, is_active=is_active, q=q, offset=page.offset, limit=page.page_size)
    return build_page(items, total, page.page, page.page_size)


@router.patch("/{coupon_id}", response_model=CouponOut)
async def update_coupon(coupon_id: IdPath, data: CouponUpdate, admin: AdminUser, session: SessionDep) -> object:
    return await coupon_service.update_coupon(session, admin, coupon_id, data)

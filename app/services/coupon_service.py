"""Coupon administration, eligibility checks and discount maths (all server-side)."""

from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import BadRequest, Conflict, NotFound
from app.core.money import to_cents
from app.database.session import transaction
from app.models import Category, Coupon, Event, User
from app.models.enums import DiscountType
from app.repositories import coupons as repo
from app.schemas.coupon import CouponCreate, CouponUpdate
from app.services import audit_service


def compute_discount(coupon: Coupon, subtotal_cents: int) -> int:
    """Discount in cents, never more than the subtotal. Percentages round down to the cent."""
    percentage = coupon.discount_type == DiscountType.percentage
    discount = subtotal_cents * coupon.value // 100 if percentage else coupon.value
    return max(0, min(discount, subtotal_cents))


async def get_eligible_coupon(
    session: AsyncSession, code: str, event: Event, subtotal_cents: int, now: datetime
) -> Coupon:
    """Return the coupon if it may be applied to this purchase, otherwise raise a specific error.

    Static rule failures are 400; an exhausted usage limit is a 409 (state conflict).
    """
    coupon = await repo.get_by_code(session, code.strip().upper())
    if coupon is None:
        raise NotFound("Coupon not found.", code="coupon_not_found")
    if not coupon.is_active:
        raise BadRequest("This coupon is not active.", code="coupon_inactive")
    if coupon.expiry_at is not None and coupon.expiry_at <= now:
        raise BadRequest("This coupon has expired.", code="coupon_expired")
    if coupon.event_id is not None and coupon.event_id != event.id:
        raise BadRequest("This coupon does not apply to this event.", code="coupon_not_applicable")
    if coupon.category_id is not None and coupon.category_id != event.category_id:
        raise BadRequest("This coupon does not apply to this event's category.", code="coupon_not_applicable")
    if subtotal_cents < coupon.min_amount_cents:
        raise BadRequest("The order total is below this coupon's minimum amount.", code="coupon_minimum_not_met")
    if coupon.usage_limit is not None and coupon.used_count >= coupon.usage_limit:
        raise Conflict("This coupon has reached its usage limit.", code="coupon_exhausted")
    return coupon


async def create_coupon(session: AsyncSession, admin: User, data: CouponCreate) -> Coupon:
    now = utcnow()
    if data.expiry_at is not None and data.expiry_at <= now:
        raise BadRequest("expiry_at must be in the future.", code="invalid_expiry")
    if data.event_id is not None and await session.get(Event, data.event_id) is None:
        raise BadRequest("The restricted event does not exist.", code="event_not_found")
    if data.category_id is not None and await session.get(Category, data.category_id) is None:
        raise BadRequest("The restricted category does not exist.", code="category_not_found")
    if await repo.get_by_code(session, data.code) is not None:
        raise Conflict("A coupon with this code already exists.", code="coupon_exists")
    value = int(data.value) if data.discount_type == DiscountType.percentage else to_cents(data.value)
    coupon = Coupon(
        code=data.code,
        discount_type=data.discount_type,
        value=value,
        expiry_at=data.expiry_at,
        usage_limit=data.usage_limit,
        min_amount_cents=to_cents(data.min_amount),
        event_id=data.event_id,
        category_id=data.category_id,
        is_active=data.is_active,
    )
    try:
        async with transaction(session):
            session.add(coupon)
            await session.flush()
            audit_service.record(
                session,
                actor_id=admin.id,
                action="coupon.create",
                resource_type="coupon",
                resource_id=coupon.id,
                details={"code": coupon.code},
            )
    except IntegrityError as exc:
        raise Conflict("A coupon with this code already exists.", code="coupon_exists") from exc
    return coupon


async def update_coupon(session: AsyncSession, admin: User, coupon_id: int, data: CouponUpdate) -> Coupon:
    coupon = await repo.get_by_id(session, coupon_id)
    if coupon is None:
        raise NotFound("Coupon not found.")
    changes = data.model_dump(exclude_unset=True)
    if changes.get("usage_limit") is not None and changes["usage_limit"] < coupon.used_count:
        raise Conflict("usage_limit cannot be lower than the number of times already used.", code="usage_limit_too_low")
    if changes.get("expiry_at") is not None and changes["expiry_at"] <= utcnow():
        raise BadRequest("expiry_at must be in the future.", code="invalid_expiry")
    async with transaction(session):
        for field, value in changes.items():
            if field == "min_amount":
                coupon.min_amount_cents = to_cents(value)
            else:
                setattr(coupon, field, value)
        audit_service.record(
            session,
            actor_id=admin.id,
            action="coupon.update",
            resource_type="coupon",
            resource_id=coupon.id,
            details={"fields": sorted(changes)},
        )
    return coupon

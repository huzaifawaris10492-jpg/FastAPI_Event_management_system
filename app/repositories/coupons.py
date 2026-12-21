from datetime import datetime

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Coupon
from app.repositories.common import count_rows, escape_like


async def get_by_code(session: AsyncSession, code: str) -> Coupon | None:
    return (await session.execute(select(Coupon).where(Coupon.code == code))).scalar_one_or_none()


async def get_by_id(session: AsyncSession, coupon_id: int) -> Coupon | None:
    return await session.get(Coupon, coupon_id)


async def list_coupons(
    session: AsyncSession, *, is_active: bool | None, q: str | None, offset: int, limit: int
) -> tuple[list[Coupon], int]:
    stmt = select(Coupon)
    if is_active is not None:
        stmt = stmt.where(Coupon.is_active == is_active)
    if q:
        stmt = stmt.where(Coupon.code.like(f"%{escape_like(q.upper())}%", escape="\\"))
    total = await count_rows(session, stmt)
    rows = await session.execute(stmt.order_by(Coupon.id.desc()).offset(offset).limit(limit))
    return list(rows.scalars()), total


async def consume(session: AsyncSession, coupon_id: int, now: datetime) -> bool:
    """Atomically count one use; fails when inactive, expired or the usage limit is reached."""
    result = await session.execute(
        update(Coupon)
        .where(
            Coupon.id == coupon_id,
            Coupon.is_active.is_(True),
            or_(Coupon.usage_limit.is_(None), Coupon.used_count < Coupon.usage_limit),
            or_(Coupon.expiry_at.is_(None), Coupon.expiry_at > now),
        )
        .values(used_count=Coupon.used_count + 1)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def release(session: AsyncSession, coupon_id: int) -> None:
    await session.execute(
        update(Coupon)
        .where(Coupon.id == coupon_id, Coupon.used_count > 0)
        .values(used_count=Coupon.used_count - 1)
        .execution_options(synchronize_session=False)
    )

import re

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequest, Conflict, NotFound
from app.database.session import transaction
from app.models import Category, Coupon, Event, User
from app.services import audit_service


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not slug:
        raise BadRequest("Category name must contain letters or digits.", code="invalid_category_name")
    return slug[:120]


async def list_categories(session: AsyncSession) -> list[Category]:
    return list((await session.execute(select(Category).order_by(Category.name))).scalars())


async def _get(session: AsyncSession, category_id: int) -> Category:
    category = await session.get(Category, category_id)
    if category is None:
        raise NotFound("Category not found.")
    return category


async def _ensure_unique(session: AsyncSession, name: str, slug: str, *, exclude_id: int | None = None) -> None:
    stmt = select(Category.id).where((func.lower(Category.name) == name.lower()) | (Category.slug == slug))
    if exclude_id is not None:
        stmt = stmt.where(Category.id != exclude_id)
    if (await session.execute(stmt)).first() is not None:
        raise Conflict("A category with this name already exists.", code="category_exists")


async def create_category(session: AsyncSession, admin: User, name: str) -> Category:
    slug = slugify(name)
    await _ensure_unique(session, name, slug)
    category = Category(name=name, slug=slug)
    try:
        async with transaction(session):
            session.add(category)
            await session.flush()
            audit_service.record(
                session, actor_id=admin.id, action="category.create", resource_type="category", resource_id=category.id
            )
    except IntegrityError as exc:
        raise Conflict("A category with this name already exists.", code="category_exists") from exc
    return category


async def rename_category(session: AsyncSession, admin: User, category_id: int, name: str) -> Category:
    category = await _get(session, category_id)
    slug = slugify(name)
    await _ensure_unique(session, name, slug, exclude_id=category_id)
    try:
        async with transaction(session):
            category.name, category.slug = name, slug
            audit_service.record(
                session, actor_id=admin.id, action="category.update", resource_type="category", resource_id=category.id
            )
    except IntegrityError as exc:
        raise Conflict("A category with this name already exists.", code="category_exists") from exc
    return category


async def delete_category(session: AsyncSession, admin: User, category_id: int) -> None:
    category = await _get(session, category_id)
    in_use = (
        await session.execute(select(func.count()).select_from(Event).where(Event.category_id == category_id))
    ).scalar_one() or (
        await session.execute(select(func.count()).select_from(Coupon).where(Coupon.category_id == category_id))
    ).scalar_one()
    if in_use:
        raise Conflict("Category is used by events or coupons and cannot be deleted.", code="category_in_use")
    async with transaction(session):
        await session.delete(category)
        audit_service.record(
            session, actor_id=admin.id, action="category.delete", resource_type="category", resource_id=category_id
        )

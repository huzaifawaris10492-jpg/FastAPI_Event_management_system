from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.database.session import transaction
from app.models import User
from app.models.enums import Role
from app.repositories import users as users_repo
from app.schemas.user import AdminUserUpdate, UserUpdate
from app.services import audit_service


async def update_profile(session: AsyncSession, user: User, data: UserUpdate) -> User:
    changes = data.model_dump(exclude_unset=True)
    new_email = changes.get("email")
    if new_email and new_email != user.email and await users_repo.get_by_email(session, new_email) is not None:
        raise Conflict("An account with this email already exists.", code="email_already_registered")
    try:
        async with transaction(session):
            for field, value in changes.items():
                setattr(user, field, value)
            await session.flush()
    except IntegrityError as exc:
        raise Conflict("An account with this email already exists.", code="email_already_registered") from exc
    return user


async def get_user(session: AsyncSession, user_id: int) -> User:
    user = await users_repo.get_by_id(session, user_id)
    if user is None:
        raise NotFound("User not found.")
    return user


async def admin_update_user(session: AsyncSession, admin: User, user_id: int, data: AdminUserUpdate) -> User:
    user = await get_user(session, user_id)
    # Prevents the last admin from locking themselves (and everyone) out.
    demoting_self = data.is_active is False or (data.role is not None and data.role != Role.admin)
    if user.id == admin.id and demoting_self:
        raise Conflict("Admins cannot deactivate or demote their own account.", code="cannot_modify_self")
    changes: dict[str, object] = {}
    if data.role is not None and data.role != user.role:
        changes["role"] = {"from": user.role.value, "to": data.role.value}
    if data.is_active is not None and data.is_active != user.is_active:
        changes["is_active"] = {"from": user.is_active, "to": data.is_active}
    if not changes:
        return user
    async with transaction(session):
        if data.role is not None:
            user.role = data.role
        if data.is_active is not None:
            user.is_active = data.is_active
        audit_service.record(
            session, actor_id=admin.id, action="user.update", resource_type="user", resource_id=user.id, details=changes
        )
    return user

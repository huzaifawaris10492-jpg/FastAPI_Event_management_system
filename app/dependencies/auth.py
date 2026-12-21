"""Authentication and role-based authorization dependencies."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Forbidden, Unauthorized
from app.core.security import decode_access_token
from app.database.session import get_session
from app.models import User
from app.models.enums import Role
from app.repositories import users as users_repo

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
TokenDep = Annotated[str | None, Depends(oauth2_scheme)]


async def _user_from_token(session: AsyncSession, token: str) -> User:
    payload = decode_access_token(token)
    if await users_repo.is_token_revoked(session, payload.jti):
        raise Unauthorized("This token has been revoked.", code="token_revoked")
    user = await users_repo.get_by_id(session, payload.user_id)
    if user is None or user.token_version != payload.token_version:
        raise Unauthorized("Invalid authentication token.", code="invalid_token")
    if not user.is_active:
        raise Forbidden("This account has been deactivated.", code="account_deactivated")
    return user


async def get_current_user(session: SessionDep, token: TokenDep) -> User:
    if not token:
        raise Unauthorized()
    return await _user_from_token(session, token)


async def get_optional_user(session: SessionDep, token: TokenDep) -> User | None:
    """For public endpoints that show more to signed-in users. A bad token is still rejected."""
    if not token:
        return None
    return await _user_from_token(session, token)


CurrentUser = Annotated[User, Depends(get_current_user)]
OptionalUser = Annotated[User | None, Depends(get_optional_user)]


def require_roles(*roles: Role) -> Callable[[User], Awaitable[User]]:
    """Reusable role guard: `Depends(require_roles(Role.admin))`."""
    allowed = set(roles)

    async def dependency(user: CurrentUser) -> User:
        if user.role not in allowed:
            raise Forbidden("You do not have permission to perform this action.", code="insufficient_role")
        return user

    return dependency


AdminUser = Annotated[User, Depends(require_roles(Role.admin))]
OrganizerUser = Annotated[User, Depends(require_roles(Role.organizer, Role.admin))]
AttendeeUser = Annotated[User, Depends(require_roles(Role.attendee))]

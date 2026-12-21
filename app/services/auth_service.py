"""Registration, login, logout and the (mocked-delivery) password-reset flow."""

from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.exceptions import BadRequest, Conflict, Forbidden, Unauthorized
from app.database.session import transaction
from app.models import PasswordResetToken, User
from app.models.enums import Role
from app.repositories import users as users_repo
from app.schemas.auth import TokenOut
from app.tasks.email import send_email


async def register(session: AsyncSession, *, name: str, email: str, password: str) -> User:
    """Create an attendee. The role is never taken from the client."""
    if await users_repo.get_by_email(session, email) is not None:
        raise Conflict("An account with this email already exists.", code="email_already_registered")
    user = User(name=name, email=email, password_hash=await security.ahash_password(password), role=Role.attendee)
    try:
        async with transaction(session):
            session.add(user)
            await session.flush()
    except IntegrityError as exc:  # lost a race with a concurrent registration
        raise Conflict("An account with this email already exists.", code="email_already_registered") from exc
    return user


async def login(session: AsyncSession, *, email: str, password: str) -> TokenOut:
    user = await users_repo.get_by_email(session, email)
    if user is None:
        await security.burn_password_check(password)
        raise Unauthorized("Incorrect email or password.", code="invalid_credentials")
    if not await security.averify_password(password, user.password_hash):
        raise Unauthorized("Incorrect email or password.", code="invalid_credentials")
    if not user.is_active:
        raise Forbidden("This account has been deactivated.", code="account_deactivated")
    issued = security.create_access_token(user.id, user.token_version)
    return TokenOut(
        access_token=issued.token,
        expires_in=get_settings().access_token_expire_minutes * 60,
    )


async def logout(session: AsyncSession, token: str) -> None:
    """Token strategy: stateless JWTs plus a jti denylist, so logout takes effect immediately."""
    payload = security.decode_access_token(token)
    async with transaction(session):
        await users_repo.revoke_token(session, payload.jti, payload.expires_at, utcnow())


async def request_password_reset(session: AsyncSession, *, email: str) -> None:
    """Create a one-time token and "e-mail" it (mock). Unknown/inactive accounts get no signal."""
    user = await users_repo.get_by_email(session, email)
    if user is None or not user.is_active:
        return
    raw, digest = security.new_reset_token()
    expires_at = utcnow() + timedelta(minutes=get_settings().password_reset_expire_minutes)
    async with transaction(session):
        session.add(PasswordResetToken(user_id=user.id, token_hash=digest, expires_at=expires_at))
    await send_email(
        user.email,
        "Reset your password",
        f"Use this token to reset your password (valid {get_settings().password_reset_expire_minutes} minutes): {raw}",
    )


async def confirm_password_reset(session: AsyncSession, *, token: str, new_password: str) -> None:
    now = utcnow()
    record = await users_repo.get_reset_token(session, security.hash_reset_token(token))
    if record is None or record.used_at is not None or record.expires_at <= now:
        raise BadRequest("The reset token is invalid or has expired.", code="invalid_reset_token")
    user = await users_repo.get_by_id(session, record.user_id)
    if user is None or not user.is_active:
        raise BadRequest("The reset token is invalid or has expired.", code="invalid_reset_token")
    new_hash = await security.ahash_password(new_password)
    async with transaction(session):
        # Compare-and-set so one token cannot be redeemed twice, even concurrently.
        claimed = await session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.id == record.id, PasswordResetToken.used_at.is_(None))
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            raise BadRequest("The reset token is invalid or has expired.", code="invalid_reset_token")
        user.password_hash = new_hash
        user.token_version += 1  # invalidates every token issued before the reset

from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.exceptions import Unauthorized
from app.core.rate_limit import rate_limit
from app.dependencies.auth import SessionDep, TokenDep
from app.dependencies.common import check_text
from app.schemas.auth import (
    LoginIn,
    PasswordResetConfirmIn,
    PasswordResetRequestIn,
    RegisterIn,
    TokenOut,
)
from app.schemas.common import MessageOut
from app.schemas.user import UserOut
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])
_limit = Depends(rate_limit("auth", "rate_limit_auth_per_window"))


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED, dependencies=[_limit])
async def register(data: RegisterIn, session: SessionDep) -> object:
    """Register a new **attendee** account. The role cannot be chosen by the client."""
    return await auth_service.register(session, name=data.name, email=data.email, password=data.password)


@router.post("/login", response_model=TokenOut, dependencies=[_limit])
async def login(data: LoginIn, session: SessionDep) -> TokenOut:
    """Exchange credentials for an expiring bearer token."""
    return await auth_service.login(session, email=data.email, password=data.password)


@router.post("/token", response_model=TokenOut, dependencies=[_limit], include_in_schema=True)
async def login_form(form: Annotated[OAuth2PasswordRequestForm, Depends()], session: SessionDep) -> TokenOut:
    """Form-based login used by the Swagger UI "Authorize" button."""
    # Form fields do not go through StrictModel, so they are checked here.
    check_text("body", "username", form.username)
    check_text("body", "password", form.password)
    return await auth_service.login(session, email=form.username.strip().lower(), password=form.password)


@router.post("/logout", response_model=MessageOut)
async def logout(session: SessionDep, token: TokenDep) -> MessageOut:
    """Revoke the current token immediately (jti denylist)."""
    if not token:
        raise Unauthorized()
    await auth_service.logout(session, token)
    return MessageOut(message="Logged out.")


@router.post(
    "/password-reset/request", response_model=MessageOut, status_code=status.HTTP_202_ACCEPTED, dependencies=[_limit]
)
async def request_password_reset(data: PasswordResetRequestIn, session: SessionDep) -> MessageOut:
    """Mock flow: a one-time token is "e-mailed" (dev log/outbox). Never reveals whether the account exists."""
    await auth_service.request_password_reset(session, email=data.email)
    return MessageOut(message="If the account exists, a reset e-mail has been sent.")


@router.post("/password-reset/confirm", response_model=MessageOut, dependencies=[_limit])
async def confirm_password_reset(data: PasswordResetConfirmIn, session: SessionDep) -> MessageOut:
    await auth_service.confirm_password_reset(session, token=data.token, new_password=data.new_password)
    return MessageOut(message="Password updated. Please log in again.")

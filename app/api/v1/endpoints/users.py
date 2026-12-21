from fastapi import APIRouter

from app.dependencies.auth import CurrentUser, SessionDep
from app.schemas.user import UserOut, UserUpdate
from app.services import user_service

router = APIRouter(prefix="/users", tags=["Users"])


@router.get("/me", response_model=UserOut)
async def read_me(user: CurrentUser) -> object:
    return user


@router.patch("/me", response_model=UserOut)
async def update_me(data: UserUpdate, user: CurrentUser, session: SessionDep) -> object:
    """Update name and/or email. Role and active status can only be changed by an admin."""
    return await user_service.update_profile(session, user, data)

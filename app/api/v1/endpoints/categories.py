from fastapi import APIRouter, status

from app.dependencies.auth import AdminUser, SessionDep
from app.dependencies.common import IdPath
from app.schemas.event import CategoryCreate, CategoryOut
from app.services import category_service

router = APIRouter(prefix="/categories", tags=["Categories"])


@router.get("", response_model=list[CategoryOut])
async def list_categories(session: SessionDep) -> object:
    return await category_service.list_categories(session)


@router.post("", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
async def create_category(data: CategoryCreate, admin: AdminUser, session: SessionDep) -> object:
    return await category_service.create_category(session, admin, data.name)


@router.patch("/{category_id}", response_model=CategoryOut)
async def rename_category(category_id: IdPath, data: CategoryCreate, admin: AdminUser, session: SessionDep) -> object:
    return await category_service.rename_category(session, admin, category_id, data.name)


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(category_id: IdPath, admin: AdminUser, session: SessionDep) -> None:
    await category_service.delete_category(session, admin, category_id)

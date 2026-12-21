from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import CurrentUser, SessionDep
from app.dependencies.common import IdPath, Pagination, get_pagination, reject_unknown_query_params
from app.schemas.common import MessageOut, Page, build_page
from app.schemas.notification import NotificationOut
from app.services import notification_service

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get("", response_model=Page[NotificationOut], dependencies=[Depends(reject_unknown_query_params)])
async def list_notifications(
    user: CurrentUser,
    session: SessionDep,
    page: Annotated[Pagination, Depends(get_pagination)],
    unread_only: Annotated[bool, Query()] = False,
) -> dict:
    items, total = await notification_service.list_notifications(
        session, user, unread_only=unread_only, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


@router.post("/read-all", response_model=MessageOut)
async def mark_all_read(user: CurrentUser, session: SessionDep) -> MessageOut:
    count = await notification_service.mark_all_read(session, user)
    return MessageOut(message=f"{count} notification(s) marked as read.")


@router.patch("/{notification_id}/read", response_model=NotificationOut)
async def mark_read(notification_id: IdPath, user: CurrentUser, session: SessionDep) -> object:
    return await notification_service.mark_read(session, user, notification_id)

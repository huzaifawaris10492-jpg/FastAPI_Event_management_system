from typing import Annotated

from fastapi import APIRouter, Depends

from app.dependencies.auth import CurrentUser, SessionDep
from app.dependencies.common import Pagination, get_pagination, reject_unknown_query_params
from app.schemas.booking import PaymentOut
from app.schemas.common import Page, build_page
from app.services import payment_service

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.get("/me", response_model=Page[PaymentOut], dependencies=[Depends(reject_unknown_query_params)])
async def my_payments(
    user: CurrentUser, session: SessionDep, page: Annotated[Pagination, Depends(get_pagination)]
) -> dict:
    items, total = await payment_service.list_my_payments(session, user, offset=page.offset, limit=page.page_size)
    return build_page(items, total, page.page, page.page_size)

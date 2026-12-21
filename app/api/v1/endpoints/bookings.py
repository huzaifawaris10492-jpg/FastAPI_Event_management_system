from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.dependencies.auth import AttendeeUser, CurrentUser, OrganizerUser, SessionDep
from app.dependencies.common import IdempotencyKey, Pagination, get_pagination, reject_unknown_query_params
from app.models.enums import BookingStatus
from app.repositories import bookings as bookings_repo
from app.schemas.booking import BookingOut, PaymentCreate, PaymentOut
from app.schemas.common import Page, build_page
from app.services import booking_service, payment_service

router = APIRouter(prefix="/bookings", tags=["Bookings"])
PageParams = Annotated[Pagination, Depends(get_pagination)]


@router.get("/me", response_model=Page[BookingOut], dependencies=[Depends(reject_unknown_query_params)])
async def my_bookings(
    user: CurrentUser,
    session: SessionDep,
    page: PageParams,
    status: Annotated[BookingStatus | None, Query()] = None,
) -> dict:
    """The caller's booking history, newest first."""
    items, total = await bookings_repo.list_for_attendee(
        session, user.id, status=status, offset=page.offset, limit=page.page_size
    )
    return build_page(items, total, page.page, page.page_size)


@router.get("/{reference}", response_model=BookingOut)
async def get_booking(reference: str, user: CurrentUser, session: SessionDep) -> object:
    """Visible to the attendee, the event's organizer and admins; anyone else gets 404."""
    return await booking_service.get_booking_for_user(session, user, reference)


@router.post("/{reference}/cancel", response_model=BookingOut)
async def cancel_booking(reference: str, user: CurrentUser, session: SessionDep) -> object:
    """Cancel before the cancellation deadline. Seats are released, paid bookings refunded,
    and the next waitlisted attendee is offered the seats."""
    return await booking_service.cancel_booking(session, user, reference)


@router.post("/{reference}/attend", response_model=BookingOut)
async def mark_attended(reference: str, user: OrganizerUser, session: SessionDep) -> object:
    """Organizer/admin check-in; only after the event has started."""
    return await booking_service.mark_attended(session, user, reference)


@router.post(
    "/{reference}/payments",
    response_model=PaymentOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Idempotent replay: the original payment is returned"}},
)
async def pay_booking(
    reference: str,
    data: PaymentCreate,
    user: AttendeeUser,
    session: SessionDep,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> object:
    """Simulated payment (no real card data). `tok_success` confirms the booking; failures release the seats."""
    payment, created = await payment_service.pay_booking(session, user, reference, data.payment_token, idempotency_key)
    if not created:
        response.status_code = status.HTTP_200_OK
    return payment

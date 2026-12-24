from fastapi import APIRouter, Depends

from app.api.v1.docs import ERROR_RESPONSES
from app.api.v1.endpoints import (
    admin,
    auth,
    bookings,
    categories,
    coupons,
    events,
    notifications,
    organizer,
    payments,
    users,
)
from app.dependencies.common import reject_control_characters

api_router = APIRouter(responses=ERROR_RESPONSES, dependencies=[Depends(reject_control_characters)])
for module in (auth, users, categories, events, bookings, payments, coupons, notifications, organizer, admin):
    api_router.include_router(module.router)

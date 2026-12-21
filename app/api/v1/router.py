from fastapi import APIRouter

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

api_router = APIRouter(responses=ERROR_RESPONSES)
for module in (auth, users, categories, events, bookings, payments, coupons, notifications, organizer, admin):
    api_router.include_router(module.router)

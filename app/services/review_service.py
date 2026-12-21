from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import Conflict, Forbidden, NotFound
from app.database.session import transaction
from app.models import Review, User
from app.models.enums import EventStatus, ReviewStatus
from app.repositories import reviews as repo
from app.schemas.review import ReviewCreate, ReviewUpdate
from app.services import audit_service, event_service


async def create_review(session: AsyncSession, user: User, event_id: int, data: ReviewCreate) -> Review:
    event = await event_service.get_visible_event(session, event_id, user)
    event_over = event.status == EventStatus.completed or utcnow() >= event.end_at
    if not event_over or not await repo.has_attended(session, event.id, user.id):
        raise Forbidden("Only attendees of a finished event can review it.", code="not_eligible_to_review")
    if await repo.get_for_attendee(session, event.id, user.id) is not None:
        raise Conflict("You have already reviewed this event; update your review instead.", code="review_exists")
    review = Review(event_id=event.id, attendee_id=user.id, rating=data.rating, comment=data.comment)
    try:
        async with transaction(session):
            session.add(review)
            await session.flush()
    except IntegrityError as exc:
        raise Conflict("You have already reviewed this event.", code="review_exists") from exc
    return review


async def update_review(session: AsyncSession, user: User, event_id: int, data: ReviewUpdate) -> Review:
    review = await repo.get_for_attendee(session, event_id, user.id)
    if review is None:
        raise NotFound("You have not reviewed this event.")
    async with transaction(session):
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(review, field, value)
    return review


async def list_event_reviews(
    session: AsyncSession, event_id: int, viewer: User | None, *, offset: int, limit: int
) -> dict:
    event = await event_service.get_visible_event(session, event_id, viewer)
    items, total = await repo.list_reviews(
        session, event_id=event.id, status=ReviewStatus.visible, offset=offset, limit=limit
    )
    average, count = await repo.rating_summary(session, event.id)
    return {"items": items, "total": total, "average_rating": average, "review_count": count}


async def moderate_review(session: AsyncSession, admin: User, review_id: int, status: ReviewStatus) -> Review:
    review = await session.get(Review, review_id)
    if review is None:
        raise NotFound("Review not found.")
    if review.status != status:
        async with transaction(session):
            previous = review.status
            review.status = status
            audit_service.record(
                session,
                actor_id=admin.id,
                action="review.moderate",
                resource_type="review",
                resource_id=review.id,
                details={"from": previous.value, "to": status.value},
            )
    return review

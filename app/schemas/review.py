from datetime import datetime

from pydantic import Field, model_validator

from app.models.enums import ReviewStatus
from app.schemas.common import ORMModel, Page, StrictModel


class ReviewCreate(StrictModel):
    rating: int = Field(strict=True, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)


class ReviewUpdate(StrictModel):
    rating: int | None = Field(default=None, strict=True, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _non_empty(self) -> "ReviewUpdate":
        if not self.model_fields_set:
            raise ValueError("Provide rating and/or comment.")
        if "rating" in self.model_fields_set and self.rating is None:
            raise ValueError("rating cannot be null.")
        return self


class ReviewModerate(StrictModel):
    status: ReviewStatus


class ReviewOut(ORMModel):
    id: int
    event_id: int
    attendee_id: int
    rating: int
    comment: str | None
    status: ReviewStatus
    created_at: datetime
    updated_at: datetime


class ReviewPage(Page[ReviewOut]):
    average_rating: float | None = Field(description="Average of visible reviews, null when there are none")
    review_count: int

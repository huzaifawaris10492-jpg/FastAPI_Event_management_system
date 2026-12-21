from datetime import datetime

from pydantic import Field, model_validator

from app.models.enums import Role
from app.schemas.common import NormalizedEmail, ORMModel, StrictModel


class UserOut(ORMModel):
    id: int
    name: str
    email: str
    role: Role
    is_active: bool
    created_at: datetime


class UserUpdate(StrictModel):
    """Self-service profile update. Role and active flag are intentionally absent."""

    name: str | None = Field(default=None, min_length=2, max_length=120)
    email: NormalizedEmail | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "UserUpdate":
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "email" in self.model_fields_set and self.email is None:
            raise ValueError("email cannot be null")
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update.")
        return self


class AdminUserUpdate(StrictModel):
    role: Role | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "AdminUserUpdate":
        if self.role is None and self.is_active is None:
            raise ValueError("Provide role and/or is_active.")
        return self

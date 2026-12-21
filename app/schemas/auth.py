from pydantic import Field, field_validator

from app.core.security import MAX_PASSWORD_BYTES
from app.schemas.common import NormalizedEmail, StrictModel


def validate_password_strength(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_BYTES} bytes.")
    if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
        raise ValueError("Password must contain at least one letter and one digit.")
    return value


class RegisterIn(StrictModel):
    name: str = Field(min_length=2, max_length=120)
    email: NormalizedEmail
    password: str = Field(min_length=8, max_length=MAX_PASSWORD_BYTES)

    _check_password = field_validator("password")(validate_password_strength)


class LoginIn(StrictModel):
    email: NormalizedEmail
    # Deliberately lenient: strength rules apply when a password is set, not when it is checked.
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_BYTES)


class TokenOut(StrictModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(strict=True, description="Seconds until the token expires")


class PasswordResetRequestIn(StrictModel):
    email: NormalizedEmail


class PasswordResetConfirmIn(StrictModel):
    token: str = Field(min_length=20, max_length=128)
    new_password: str = Field(min_length=8, max_length=MAX_PASSWORD_BYTES)

    _check_password = field_validator("new_password")(validate_password_strength)

"""Centralised, environment-based configuration (Pydantic Settings)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ALLOWED_DB_PREFIXES = ("postgresql+asyncpg://", "sqlite+aiosqlite://")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Event & Workshop Management Platform"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Database: async drivers only (PostgreSQL for real use, SQLite for local/test).
    database_url: str = "sqlite+aiosqlite:///./event_platform.db"
    sql_echo: bool = False

    # Authentication. The secret has no default on purpose: the app refuses to start without one.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = Field(30, ge=1, le=1440)
    password_reset_expire_minutes: int = Field(30, ge=5, le=1440)
    bcrypt_rounds: int = Field(12, ge=4, le=16)

    # Comma-separated list of approved frontend origins.
    cors_origins: str = "http://localhost:3000"

    # Business rules (named, documented in the README).
    pending_hold_minutes: int = Field(15, ge=1, le=1440)
    cancellation_cutoff_hours: int = Field(24, ge=0, le=720)
    max_seats_per_booking: int = Field(10, ge=1, le=100)

    # Background work.
    expiry_sweeper_enabled: bool = True
    expiry_sweep_interval_seconds: int = Field(60, ge=1)

    # Rate limiting for sensitive endpoints (in-memory, per client address).
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = Field(60, ge=1)
    rate_limit_auth_per_window: int = Field(10, ge=1)
    rate_limit_coupon_per_window: int = Field(30, ge=1)

    @field_validator("database_url")
    @classmethod
    def _async_driver_only(cls, value: str) -> str:
        if not value.startswith(_ALLOWED_DB_PREFIXES):
            raise ValueError("DATABASE_URL must use an async driver: postgresql+asyncpg:// or sqlite+aiosqlite://")
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _no_placeholder_secret(cls, value: str) -> str:
        if value.lower().startswith(("replace-with", "change-me", "changeme")):
            raise ValueError("JWT_SECRET is still the placeholder value; generate a real secret")
        return value

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard_origin(cls, value: str) -> str:
        if "*" in value:
            raise ValueError("CORS_ORIGINS must list explicit origins; '*' is not allowed")
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment

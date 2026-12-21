"""Single source of "now" so every time-dependent rule can be tested deterministically."""

from datetime import UTC, datetime

_override: datetime | None = None


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return _override if _override is not None else datetime.now(UTC)


def set_override(value: datetime | None) -> None:
    """Freeze the clock (tests only). Pass None to restore the real clock."""
    global _override
    if value is not None and value.tzinfo is None:
        raise ValueError("clock override must be timezone-aware")
    _override = value

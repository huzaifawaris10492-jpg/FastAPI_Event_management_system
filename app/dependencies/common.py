"""Pagination, strict query parameters and the idempotency header."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Header, Path, Query, Request
from fastapi.dependencies.models import Dependant
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.core.exceptions import BadRequest
from app.schemas.common import FORBIDDEN_CHARS_MESSAGE, MAX_ID, has_forbidden_chars

IdPath = Annotated[int, Path(ge=1, le=MAX_ID, description="Numeric resource id")]


@dataclass(frozen=True)
class Pagination:
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def get_pagination(
    page: Annotated[int, Query(ge=1, le=100_000, description="1-based page number")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Items per page (max 100)")] = 20,
) -> Pagination:
    return Pagination(page=page, page_size=page_size)


def _declared_query_names(dependant: Dependant) -> set[str]:
    names = {param.alias for param in dependant.query_params}
    for sub in dependant.dependencies:
        names |= _declared_query_names(sub)
    return names


async def reject_unknown_query_params(request: Request) -> None:
    """Misspelt filters must fail loudly instead of silently returning unfiltered data."""
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return
    unknown = sorted(set(request.query_params.keys()) - _declared_query_names(route.dependant))
    if unknown:
        raise BadRequest(
            f"Unknown query parameter(s): {', '.join(unknown)}.",
            code="unknown_query_parameter",
            details=[{"field": name, "message": "not supported"} for name in unknown],
        )


def check_text(location: str, name: str, value: str) -> None:
    """Raise the standard 422 response if a raw string contains forbidden characters."""
    if has_forbidden_chars(value):
        raise RequestValidationError([{"loc": (location, name), "msg": FORBIDDEN_CHARS_MESSAGE}])


async def reject_control_characters(request: Request) -> None:
    """Applied to every API route: path and query values must never reach the database unchecked."""
    for name, value in request.path_params.items():
        check_text("path", name, str(value))
    for name, value in request.query_params.multi_items():
        check_text("query", name, value)


def as_utc(value: datetime | None) -> datetime | None:
    """Query-string datetimes without an offset are interpreted as UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=64,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="Optional. Repeating a request with the same key returns the original result.",
    ),
]

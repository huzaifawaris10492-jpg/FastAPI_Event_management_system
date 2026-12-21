"""Query helpers shared by repositories."""

from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


async def count_rows(session: AsyncSession, stmt: Select[Any]) -> int:
    """Count the rows a SELECT would return (ordering stripped)."""
    result = await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))
    return int(result.scalar_one())


def escape_like(value: str) -> str:
    """Escape LIKE wildcards so user text is matched literally (use with escape='\\')."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

"""Small in-memory sliding-window rate limiter for sensitive endpoints.

Limitations (documented in the README): state is per process and keyed by the
client address seen by the app, so it needs a shared store (e.g. Redis) and a
trusted proxy header configuration for multi-instance deployments.
"""

import math
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import Request

from app.core.config import get_settings
from app.core.exceptions import RateLimited

_MAX_KEYS = 10_000


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        if len(self._hits) > _MAX_KEYS:
            self._prune(now, window_seconds)
        hits = self._hits[key]
        while hits and now - hits[0] >= window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = max(1, math.ceil(window_seconds - (now - hits[0])))
            raise RateLimited(
                "Too many requests. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)

    def _prune(self, now: float, window_seconds: int) -> None:
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= window_seconds]:
            del self._hits[key]

    def reset(self) -> None:
        self._hits.clear()


limiter = RateLimiter()


def rate_limit(scope: str, limit_setting: str) -> Callable[[Request], Awaitable[None]]:
    """Build a dependency limiting `scope` by client address; the limit is read from settings."""

    async def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        host = request.client.host if request.client else "unknown"
        limiter.check(f"{scope}:{host}", getattr(settings, limit_setting), settings.rate_limit_window_seconds)

    return dependency

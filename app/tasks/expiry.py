"""Background sweeper that releases expired pending reservations."""

import asyncio
import logging

from app.core.config import get_settings
from app.database.session import get_sessionmaker
from app.services import booking_service

logger = logging.getLogger(__name__)


async def sweep_once() -> int:
    async with get_sessionmaker()() as session:
        return await booking_service.expire_pending(session)


async def run_sweeper() -> None:
    interval = get_settings().expiry_sweep_interval_seconds
    while True:
        try:
            released = await sweep_once()
            if released:
                logger.info("Released %d expired reservation(s)", released)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Expiry sweep failed; will retry")
        await asyncio.sleep(interval)

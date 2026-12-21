"""Development/mock e-mail delivery. Nothing is ever sent over the network."""

import logging
from dataclasses import dataclass

from app.core.config import get_settings

logger = logging.getLogger(__name__)
_MAX_OUTBOX = 1000


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    body: str


outbox: list[EmailMessage] = []


def clear_outbox() -> None:
    outbox.clear()


async def send_email(to: str, subject: str, body: str) -> None:
    """Record the message in the in-memory outbox and log it (body only outside production)."""
    outbox.append(EmailMessage(to=to, subject=subject, body=body))
    del outbox[:-_MAX_OUTBOX]
    if get_settings().environment == "production":
        logger.info("MOCK EMAIL to=%s subject=%s", to, subject)
    else:
        logger.info("MOCK EMAIL to=%s subject=%s\n%s", to, subject, body)

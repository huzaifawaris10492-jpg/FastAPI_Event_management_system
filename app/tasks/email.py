"""Development/mock e-mail delivery. Nothing is ever sent over the network."""

import logging
from dataclasses import dataclass

from app.core.config import get_settings

logger = logging.getLogger(__name__)
_MAX_OUTBOX = 1000

# Subjects/emails that must never have their body logged, in any
# environment. A password-reset email contains a reset token (or a link
# containing one) that is just as sensitive as the password itself —
# whoever can read the logs could reset any account. Match is
# case-insensitive and intentionally broad on the word "reset" so this
# also covers a future "account recovery" or "reset your password" email
# without needing to update this list each time the subject wording changes.
_SENSITIVE_SUBJECT_MARKERS = ("reset", "recovery", "verify", "verification")


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    body: str


outbox: list[EmailMessage] = []


def clear_outbox() -> None:
    outbox.clear()


def _is_sensitive(subject: str) -> bool:
    lowered = subject.lower()
    return any(marker in lowered for marker in _SENSITIVE_SUBJECT_MARKERS)


async def send_email(to: str, subject: str, body: str) -> None:
    """Record the message in the in-memory outbox and log it.

    The body is withheld from logs for sensitive emails (password reset,
    account recovery, email verification) in every environment, not just
    production — these bodies can contain tokens that grant account
    access, and development/staging logs are still logs someone can read.
    """
    outbox.append(EmailMessage(to=to, subject=subject, body=body))
    del outbox[:-_MAX_OUTBOX]

    if get_settings().environment == "production" or _is_sensitive(subject):
        logger.info("MOCK EMAIL to=%s subject=%s", to, subject)
    else:
        logger.info("MOCK EMAIL to=%s subject=%s\n%s", to, subject, body)

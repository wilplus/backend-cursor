"""Password and sign-in mail. The MVP sends none of its own (N832)."""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def send_email_resend(
    *,
    to: str,
    subject: str,
    html: str,
    text: str | None = None,
    from_addr: str | None = None,
    headers: dict[str, str] | None = None,
    attachments: list[dict] | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Mail is off. Password reset stays with sign-in."""
    logger.info("send_email_resend: mail is off (to=%s)", to)
    return {"status": "pending", "sent": False}

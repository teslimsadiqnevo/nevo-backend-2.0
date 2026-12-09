"""Failures that must reach someone at Nevo (S124, Lydia's 8 Dec rulings, section 7).

Two failures reached nobody: a lesson upload that fails to process (the
teacher sees it, but stops uploading rather than filing a ticket), and a
school sign-in (SSO) that fails (a school's teachers locked out, nobody
inside Nevo aware). Each now sends an email to support.

Best effort, after the failure is recorded, never instead of it. The email
carries identifiers and the kind of failure, never lesson content or a
child's details: the reference finds the rest.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from nevo.notifications.branding import render_alert

logger = logging.getLogger(__name__)

#: subject, lines -> sent (or quietly not).
Alert = Callable[[str, list[str]], Awaitable[None]]


class SupportAlertSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    #: Comma-separated. Empty turns the alerts off.
    recipients: str = Field(
        default="support@nevolearning.com", validation_alias="SUPPORT_ALERT_RECIPIENTS"
    )

    @property
    def addresses(self) -> list[str]:
        return [item.strip() for item in self.recipients.split(",") if item.strip()]


def support_alert(delivery: object) -> Alert:
    """An Alert that emails support through the app's own delivery."""

    from nevo.notifications.email import ResendEmailDelivery

    async def send(subject: str, lines: list[str]) -> None:
        if not isinstance(delivery, ResendEmailDelivery) or not delivery.configured:
            logger.warning("Support alert not sent, email is not configured: %s", subject)
            return
        for address in SupportAlertSettings().addresses:
            try:
                await delivery.send(
                    to=address,
                    subject=subject,
                    text="\n".join(lines),
                    html=render_alert(heading=subject, lines=lines),
                )
            except Exception:
                logger.warning("Support alert to %s failed: %s", address, subject, exc_info=True)

    return send


class Throttle:
    """Once per key per window, so one broken school sends one email, not hundreds."""

    def __init__(self, window: timedelta) -> None:
        self.window = window
        self._last: dict[str, datetime] = {}

    def allow(self, key: str, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        last = self._last.get(key)
        if last is not None and now - last < self.window:
            return False
        self._last[key] = now
        return True

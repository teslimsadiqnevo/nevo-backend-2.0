import logging
from base64 import b64encode

import httpx
from pydantic import AliasChoices, AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from nevo.synthetic import is_reserved_address

RESEND_API_URL = "https://api.resend.com/emails"

logger = logging.getLogger(__name__)


class EmailSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    resend_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="RESEND_API_KEY",
    )
    from_address: str = Field(
        default="Nevo <noreply@nevolearning.com>",
        validation_alias=AliasChoices("RESEND_FROM_ADDRESS", "EMAIL_FROM_ADDRESS"),
    )
    frontend_base_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:3000"),
        validation_alias="EMAIL_FRONTEND_BASE_URL",
    )


class EmailDeliveryUnavailableError(RuntimeError):
    pass


class ResendEmailDelivery:
    def __init__(self, settings: EmailSettings) -> None:
        self._settings = settings

    @property
    def configured(self) -> bool:
        return self._settings.resend_api_key is not None

    @property
    def frontend_base_url(self) -> str:
        return str(self._settings.frontend_base_url).rstrip("/")

    async def send(
        self,
        *,
        to: str,
        subject: str,
        text: str,
        html: str | None = None,
        attachment: tuple[str, bytes] | None = None,
    ) -> None:
        """Send one email.

        ``text`` is always sent and is what a plain-text client renders, so it
        has to stand on its own. ``html`` is optional and additive.
        """
        if is_reserved_address(to):
            # A seeded account's address (nevo.synthetic). It can never be
            # delivered, and it must never cost a send or a bounce: nothing
            # seeded reaches a real inbox, and nothing asks Resend to try.
            logger.info("Not sending to reserved address %s: %s", to, subject)
            return
        if self._settings.resend_api_key is None:
            logger.error("Email not sent, Resend is not configured: %s", subject)
            raise EmailDeliveryUnavailableError("Resend email delivery is not configured")
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    RESEND_API_URL,
                    headers={
                        "Authorization": (
                            f"Bearer {self._settings.resend_api_key.get_secret_value()}"
                        ),
                        "Content-Type": "application/json",
                    },
                    json={
                        "from": self._settings.from_address,
                        "to": [to],
                        "subject": subject,
                        "text": text,
                        **({"html": html} if html else {}),
                        **(
                            {
                                "attachments": [
                                    {
                                        "filename": attachment[0],
                                        "content": b64encode(attachment[1]).decode("ascii"),
                                    }
                                ]
                            }
                            if attachment
                            else {}
                        ),
                    },
                )
        except httpx.HTTPError as error:
            # Logged here, once, because most callers catch this and carry on
            # (a sign-up is not failed over the email provider), which left a
            # failed send with no trace anywhere.
            logger.error(
                "Email not sent, Resend unreachable (%s): %s", type(error).__name__, subject
            )
            # A timeout or a refused connection is the email being unavailable,
            # same as Resend saying no - and it has to say so in those terms.
            # Escaping uncaught, it reached the client as a bare 500 with no
            # code, after the accounts had already been written: the admin saw
            # a failure, retried, and half a roster existed twice. SCRUM-118.
            raise EmailDeliveryUnavailableError(
                f"Resend could not be reached: {type(error).__name__}"
            ) from error
        if response.is_error:
            # Resend's own reason (a domain not verified, a key revoked, a
            # rate limit). The body never carries the key; the address is
            # left out so the log holds no personal data.
            logger.error(
                "Email not sent, Resend refused it with %s: %s (%s)",
                response.status_code,
                subject,
                response.text[:300],
            )
            raise EmailDeliveryUnavailableError(
                f"Resend rejected the email with status {response.status_code}"
            )

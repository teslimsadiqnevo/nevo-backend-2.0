"""The one request a parent gets asks for the whole permission (L241)."""

from __future__ import annotations

from uuid import uuid4

from nevo.consent.cross_border import WHERE
from nevo.consent.worker import EMAIL_SUBJECT, ConsentDeliveryWorker
from nevo.domain.consent.vocabulary import ConsentNotificationKind, ParentContactMethod

LINK = "https://app.nevo.test/parent/consent/t"


async def test_the_worker_sends_the_permission_with_the_provider_page() -> None:
    sent: list[dict[str, str]] = []

    class Mailer:
        frontend_base_url = "https://app.nevo.test"

        async def send(self, **email: str) -> None:
            sent.append(email)

    async def claim():
        return (
            uuid4(),
            ParentContactMethod.EMAIL,
            "ada@example.com",
            LINK,
            ConsentNotificationKind.REQUEST,
            "Tobi",
            None,
        )

    async def done(*_: object) -> None:
        return None

    worker = ConsentDeliveryWorker(sessions=None, email=Mailer())  # type: ignore[arg-type]
    worker._claim = claim  # type: ignore[method-assign]
    worker._sent = done  # type: ignore[method-assign]
    await worker.process_next()

    (email,) = sent
    assert email["subject"] == EMAIL_SUBJECT
    assert (
        "This is one permission. It covers Tobi using Nevo to study, and it covers their "
        f"work being handled outside Nigeria.\n\n{WHERE}"
    ) in email["text"]
    for body in (email["text"], email["html"]):
        assert "https://app.nevo.test/legal/providers" in body
        assert "If you do not agree, Tobi cannot use Nevo." in body
        assert LINK in body

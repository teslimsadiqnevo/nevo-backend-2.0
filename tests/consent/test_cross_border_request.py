"""S65: the cross-border request goes as its own link once data processing is given.

Lydia, 10 Dec: unheld, its own request, and withdrawing it keeps the child's
access. The automatic send waits for L241 (cross_border.REQUEST_ON).
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from nevo.consent import cross_border
from nevo.consent.service import ConsentService
from nevo.consent.worker import consent_message
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.entities import ConsentActor
from nevo.domain.consent.vocabulary import ParentContactMethod

from .fakes import FixedConsentTokenService, MemoryConsentRepository

PROVIDERS = "https://app.nevo.test/legal/providers"
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


async def _parent_agrees(granted: frozenset[ConsentType]) -> MemoryConsentRepository:
    repository = MemoryConsentRepository()
    service = ConsentService(
        repository=repository,
        token_service=FixedConsentTokenService(),
        public_base_url="https://app.nevo.test/",
        now=lambda: NOW,
    )
    await service.request_parent_consent(
        ConsentActor(user_id=uuid4(), school_id=uuid4()),
        student_id=uuid4(),
        parent_name="Ada Parent",
        parent_contact="ada@example.com",
        contact_method=ParentContactMethod.EMAIL,
        consent_types=frozenset({ConsentType.DATA_PROCESSING}),
    )
    await service.complete_parent_consent(
        token=FixedConsentTokenService.token, granted_types=granted
    )
    return repository


def _asked(repository: MemoryConsentRepository) -> list[frozenset[ConsentType]]:
    return [draft.consent_types for draft in repository.requests.values()]


async def test_agreeing_to_data_processing_sends_the_cross_border_question(monkeypatch) -> None:
    monkeypatch.setattr(cross_border, "REQUEST_ON", True)

    repository = await _parent_agrees(frozenset({ConsentType.DATA_PROCESSING}))

    assert frozenset({ConsentType.CROSS_BORDER_TRANSFER}) in _asked(repository)


async def test_nothing_is_sent_while_the_switch_is_off(monkeypatch) -> None:
    monkeypatch.setattr(cross_border, "REQUEST_ON", False)

    repository = await _parent_agrees(frozenset({ConsentType.DATA_PROCESSING}))

    assert frozenset({ConsentType.CROSS_BORDER_TRANSFER}) not in _asked(repository)


async def test_a_parent_who_declined_is_not_asked_the_next_question(monkeypatch) -> None:
    monkeypatch.setattr(cross_border, "REQUEST_ON", True)

    repository = await _parent_agrees(frozenset())

    assert frozenset({ConsentType.CROSS_BORDER_TRANSFER}) not in _asked(repository)


@pytest.mark.parametrize("name", ["Tobi", None])
def test_its_email_makes_no_promise_that_learning_waits_on_it(name) -> None:
    words = cross_border.text("https://app.nevo.test/parent/consent/t", name, "", PROVIDERS)

    # Lydia's words whole, and no shorter list of countries beside them.
    assert words.count(cross_border.WHERE) == 1
    rest = words.replace(cross_border.WHERE, "")
    assert not any(place in rest for place in ("Ireland", "Germany", "United", "Netherlands"))
    assert "does not stop" in words
    assert "begins as soon as you give permission" not in words
    assert "begins as soon as you give permission" in consent_message("u", name)


async def test_the_worker_sends_a_cross_border_link_with_its_own_email() -> None:
    from nevo.consent.worker import ConsentDeliveryWorker
    from nevo.domain.consent.vocabulary import ConsentNotificationKind

    sent: list[dict[str, str]] = []

    class Mailer:
        frontend_base_url = "https://app.nevo.test"

        async def send(self, **email: str) -> None:
            sent.append(email)

    worker = ConsentDeliveryWorker(sessions=None, email=Mailer())  # type: ignore[arg-type]

    async def claim(cross_border_ask: bool):
        return (
            uuid4(),
            ParentContactMethod.EMAIL,
            "ada@example.com",
            "https://app.nevo.test/parent/consent/t",
            ConsentNotificationKind.REQUEST,
            "Tobi",
            None,
            cross_border_ask,
        )

    async def done(*_: object) -> None:
        return None

    worker._sent = done  # type: ignore[method-assign]
    for ask in (True, False):
        worker._claim = lambda ask=ask: claim(ask)  # type: ignore[method-assign]
        await worker.process_next()

    assert sent[0]["subject"] == cross_border.SUBJECT
    assert "Ireland" in sent[0]["text"] and "Ireland" in sent[0]["html"]
    # The provider page's link sits beneath her sentence, in this email only.
    for body in ("text", "html"):
        assert sent[0][body].index("handled in this way") < sent[0][body].index(PROVIDERS)
        assert PROVIDERS not in sent[1][body]
    assert sent[1]["subject"] != cross_border.SUBJECT

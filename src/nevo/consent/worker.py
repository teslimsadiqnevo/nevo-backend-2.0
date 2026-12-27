import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.consent import cross_border, parent_notices
from nevo.db.models.account import User
from nevo.db.models.consent import (
    ConsentInvitation,
    ConsentInvitationItem,
    ConsentNotificationOutbox,
)
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.vocabulary import (
    ConsentDeliveryStatus,
    ConsentNotificationKind,
    ParentContactMethod,
)
from nevo.notifications.branding import render_email
from nevo.notifications.email import ResendEmailDelivery
from nevo.notifications.links import providers_url

MAX_ATTEMPTS = 6
EMAIL_SUBJECT = "Review your child's Nevo consent request"
RECEIPT_SUBJECT = "Your Nevo consent - a copy for your records"


def opening_line(child_name: str | None) -> str:
    """What the parent reads first. Copy from the CEO, 29 September.

    It replaces "Nevo needs your confirmation before your child's learning
    data is used", which asked for something without saying what turned on it.
    This says what the parent's answer actually decides, and it is true: a
    child whose consent is outstanding is refused at the door with
    consent_pending, so nothing does start before then.
    """

    if child_name:
        return (
            f"{child_name}'s learning begins as soon as you give permission. "
            "Nothing starts before then."
        )
    # No first name on the roster. The same promise, without pretending to a
    # name we do not have.
    return (
        "Your child's learning begins as soon as you give permission. Nothing starts before then."
    )


LAGOS = ZoneInfo("Africa/Lagos")


def expiry_line(expires_at: datetime | None) -> str:
    """The link's own date (S91). It said "in 7 days" while links lasted 30.

    A date stays true whatever the lifetime is, and Lagos is where the parent
    reads it.
    """

    if expires_at is None:
        return ""
    day = expires_at.astimezone(LAGOS)
    return f"This link expires on {day.day} {day:%B %Y}. "


def consent_message(
    consent_url: str, child_name: str | None = None, expires_at: datetime | None = None
) -> str:
    return (
        f"{opening_line(child_name)} "
        f"Review and respond here: {consent_url}\n\n"
        f"{expiry_line(expires_at)}If you did not expect this, ignore this message."
    )


def consent_html(
    consent_url: str, child_name: str | None = None, expires_at: datetime | None = None
) -> str:
    """The same words as the plain-text version, in Nevo's shell.

    This is the message most likely to be mistaken for a phishing attempt: it
    arrives unexpectedly, mentions somebody's child, and asks them to click.
    Looking like Nevo is part of it being trustworthy.
    """

    return render_email(
        heading="A decision about your child's learning",
        # The preview line an inbox shows before the mail is opened. It
        # carried the same sentence the new copy replaced, so leaving it would
        # have put the struck wording back in front of every parent, in the
        # one line they read first.
        preheader=f"Nothing starts until you give permission. {expiry_line(expires_at)}".strip(),
        paragraphs=[opening_line(child_name)],
        cta=("Review and respond", consent_url),
        footnote=(
            f"{expiry_line(expires_at)}If you did not expect this, you can "
            "ignore this message, and nothing about your child changes."
        ),
    )


#: The receipt's withdraw line, Lydia's words (4 Dec). The permanent route
#: goes first so a skimming parent never reads the link's life as a limit on
#: the right. Sent only once the app's withdraw page is confirmed
#: (PARENT_WITHDRAW_PATH); until then a receipt carries no link.
WITHDRAW_LINE = (
    "You can withdraw this consent at any time from your Nevo parent account, "
    "or from this link for the next 30 days: {url}"
)


def receipt_html(withdraw_url: str = "") -> str:
    """The text version's words, in Nevo's shell."""

    paragraphs = ["You gave consent for your child to use Nevo. This message is your copy."]
    if withdraw_url:
        paragraphs.append(WITHDRAW_LINE.format(url=withdraw_url))
    else:
        paragraphs.append(
            "You can withdraw that consent at any time, or ask what data we "
            "hold, from the link your school sent you."
        )
    return render_email(
        heading="Your consent has been recorded",
        preheader="This message is your copy.",
        paragraphs=paragraphs,
        footnote="If this was not you, contact your school straight away.",
    )


def receipt_message(withdraw_url: str = "") -> str:
    """The copy the consent page promises the parent.

    It carried no link, as one more thing to forward or phish. Lydia's L40
    (2 Dec) puts the withdraw link in it: withdrawing must never depend on
    finding an old email, nor on a link that consenting has used up. The
    link withdraws one consent, once, within thirty days.
    """
    middle = (
        WITHDRAW_LINE.format(url=withdraw_url)
        if withdraw_url
        else (
            "You can withdraw that consent at any time, or ask what data we hold, "
            "from the link your school sent you."
        )
    )
    return (
        "You gave consent for your child to use Nevo. This message is your copy.\n\n"
        f"{middle}\n\n"
        "If this was not you, contact your school straight away."
    )


class ConsentDeliveryWorker:
    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        email: ResendEmailDelivery,
        # Consent email delivery, 5s -> 20s. Nobody is watching the
        # queue; the API was paying for the watching. 19 November.
        poll_seconds: float = 20,
    ) -> None:
        self._sessions = sessions
        self._email = email
        self._poll_seconds = poll_seconds
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="consent-delivery")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def process_next(self) -> bool:
        claimed = await self._claim()
        if claimed is None:
            return False
        (
            outbox_id,
            _method,
            destination,
            consent_url,
            kind,
            child_name,
            expires_at,
            cross_border_ask,
        ) = claimed
        is_receipt = kind is ConsentNotificationKind.RECEIPT
        notice = {
            ConsentNotificationKind.WITHDRAWAL_NOTICE: (
                parent_notices.WITHDRAWAL_SUBJECT,
                parent_notices.WITHDRAWAL_HEADING,
                parent_notices.withdrawal_paragraphs,
            ),
            ConsentNotificationKind.WRITTEN_NOTICE: (
                parent_notices.WRITTEN_SUBJECT,
                parent_notices.WRITTEN_HEADING,
                parent_notices.written_paragraphs,
            ),
        }.get(kind)
        if notice is not None:
            subject, heading, words = notice
            message = "\n\n".join(words(child_name))
            html = render_email(heading=heading, paragraphs=words(child_name))
        elif is_receipt:
            subject = RECEIPT_SUBJECT
            message = receipt_message(consent_url)
            html = receipt_html(consent_url)
        elif cross_border_ask:
            expiry = expiry_line(expires_at)
            subject = cross_border.SUBJECT
            providers = providers_url(self._email.frontend_base_url)
            message = cross_border.text(consent_url, child_name, expiry, providers)
            html = render_email(
                heading=cross_border.HEADING,
                paragraphs=cross_border.paragraphs(child_name, providers),
                cta=(cross_border.CTA, consent_url),
                footnote=cross_border.footnote(expiry),
            )
        else:
            subject = EMAIL_SUBJECT
            message = consent_message(consent_url, child_name, expires_at)
            html = consent_html(consent_url, child_name, expires_at)
        try:
            await self._email.send(to=destination, subject=subject, text=message, html=html)
        except Exception as error:
            await self._failed(outbox_id, error)
        else:
            await self._sent(outbox_id)
        return True

    async def _run(self) -> None:
        while True:
            if not await self.process_next():
                await asyncio.sleep(self._poll_seconds)

    async def _claim(
        self,
    ) -> (
        tuple[
            UUID,
            ParentContactMethod,
            str,
            str,
            ConsentNotificationKind,
            str | None,
            datetime | None,
            bool,
        ]
        | None
    ):
        now = datetime.now(UTC)
        async with self._sessions.begin() as session:
            record = await session.scalar(
                select(ConsentNotificationOutbox)
                .where(
                    ConsentNotificationOutbox.status.in_(
                        (ConsentDeliveryStatus.QUEUED, ConsentDeliveryStatus.FAILED)
                    ),
                    ConsentNotificationOutbox.attempt_count < MAX_ATTEMPTS,
                    ConsentNotificationOutbox.next_attempt_at <= now,
                    # A request is blanked once used so the link is not sent
                    # again; a receipt never carries one in the first place.
                    or_(
                        ConsentNotificationOutbox.kind.in_(
                            (
                                ConsentNotificationKind.RECEIPT,
                                ConsentNotificationKind.WITHDRAWAL_NOTICE,
                                ConsentNotificationKind.WRITTEN_NOTICE,
                            )
                        ),
                        ConsentNotificationOutbox.consent_url != "",
                    ),
                )
                .order_by(ConsentNotificationOutbox.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if record is None:
                return None
            record.status = ConsentDeliveryStatus.PROCESSING
            record.attempt_count += 1
            record.last_error = None
            # The child's own name, so the email can say whose learning is
            # waiting. One join, inside the claim that is already open.
            named = (
                await session.execute(
                    select(User.first_name, ConsentInvitation.expires_at)
                    .join(ConsentInvitation, ConsentInvitation.student_id == User.id)
                    .where(ConsentInvitation.id == record.invitation_id)
                )
            ).first()
            child_name, expires_at = named if named is not None else (None, None)
            if record.invitation_id is None and record.student_id is not None:
                # A notice (S92) belongs to no invitation; it names the child.
                child_name = await session.scalar(
                    select(User.first_name).where(User.id == record.student_id)
                )
            # A link asks one thing (S42). The cross-border question has its
            # own words, since the data-processing email's promise is untrue
            # for it (S65, nevo.consent.cross_border).
            asks = set(
                await session.scalars(
                    select(ConsentInvitationItem.consent_type).where(
                        ConsentInvitationItem.invitation_id == record.invitation_id
                    )
                )
            )
            cross_border = asks == {ConsentType.CROSS_BORDER_TRANSFER}
            return (
                record.id,
                record.contact_method,
                record.destination,
                record.consent_url,
                record.kind,
                child_name,
                expires_at,
                cross_border,
            )

    async def _sent(self, outbox_id: UUID) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(ConsentNotificationOutbox, outbox_id)
            if record is not None:
                record.status = ConsentDeliveryStatus.SENT
                record.sent_at = datetime.now(UTC)

    async def _failed(self, outbox_id: UUID, error: Exception) -> None:
        async with self._sessions.begin() as session:
            record = await session.get(ConsentNotificationOutbox, outbox_id)
            if record is not None:
                record.status = ConsentDeliveryStatus.FAILED
                record.last_error = str(error)[:1000]
                record.next_attempt_at = datetime.now(UTC) + timedelta(
                    minutes=min(60, 2 ** max(0, record.attempt_count - 1))
                )

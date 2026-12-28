"""/me tables: purchased months (Phase 4), predictions and contact requests (Phase 6)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base


class MePurchase(Base):
    """One checkout a /me learner started, and the month it bought if paid.

    Holds nothing about the instrument used to pay: no card, no authorization
    code, no customer code. tests/test_nevo_stores_no_payment_token.py holds
    this table to it. The one card a learner has let Nevo renew with is
    MeRenewal's.
    """

    __tablename__ = "me_purchases"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'success', 'failed', 'abandoned')", name="status_known"
        ),
        CheckConstraint(
            "(status = 'success') = (period_start IS NOT NULL AND period_end IS NOT NULL)",
            name="a_paid_month_has_a_period",
        ),
        Index("ix_me_purchases_learner_period", "learner_id", "period_end"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    learner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    tier_key: Mapped[str] = mapped_column(String(20), nullable=False)
    #: What was charged, VAT included.
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The VAT inside amount_minor. Zero for a month sold before VAT was added
    #: on top (Lydia, 28 December).
    vat_minor: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reference: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    #: Made in Paystack's test mode (PAYSTACK_MODE=test): test card, no money.
    #: Never revenue, whatever amount_minor says.
    test_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Started on a screen that says the month renews, so a card that pays it
    #: may be kept (nevo.me.renewals).
    renews: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Made by the renewal job, not by the learner.
    automatic: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    provider_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The seven-day reminder (Lydia, ruling F).
    reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The notice on the day the month lapses (ruling F, migration 0155).
    lapse_notice_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Paystack's hosted page, so an abandoned checkout can be reopened and
    #: finished (Lydia, 28 November). A page link: it charges nobody.
    checkout_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The checkout still unfinished when this one was started (0156).
    replaces_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    #: Set on the second of such a pair to succeed. Both months are kept.
    double_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    double_paid_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    double_paid_alerted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MeRenewal(Base):
    """The card a learner's paid month renews on, until they cancel.

    One a learner. The token charges this card for this email with Nevo's own
    Paystack key and nothing else. It is never sent to the app, and it goes
    with the account, or once a cancelled month has run out.
    """

    __tablename__ = "me_renewals"

    learner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    tier_key: Mapped[str] = mapped_column(String(20), nullable=False)
    authorization_code: Mapped[str] = mapped_column(String(200), nullable=False)
    authorization_email: Mapped[str] = mapped_column(String(255), nullable=False)
    card_brand: Mapped[str | None] = mapped_column(String(40), nullable=True)
    card_last_four: Mapped[str] = mapped_column(String(4), nullable=False)
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: The learner turned renewal off.
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The card was refused on every attempt, so Nevo stopped trying.
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    @property
    def on(self) -> bool:
        return self.cancelled_at is None and self.declined_at is None


class MeCheckPrediction(Base):
    """The level a learner expected to reach in a lesson's check, said beforehand.

    The outcome is read from the attempts made after predicted_at, never
    stored beside it, so the two cannot disagree. Ruling D1.
    """

    __tablename__ = "me_check_predictions"
    __table_args__ = (
        CheckConstraint(
            "predicted_level IN ('knowledge', 'application', 'analysis')",
            name="predicted_level_known",
        ),
        Index("ix_me_check_predictions_learner_lesson", "learner_id", "lesson_id", "predicted_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    learner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    predicted_level: Mapped[str] = mapped_column(String(20), nullable=False)
    predicted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MeContactRequest(Base):
    """A waitlist sign-up or an enquiry. Creates no account; touches no tier."""

    __tablename__ = "me_contact_requests"
    __table_args__ = (
        CheckConstraint("kind IN ('waitlist', 'enquiry')", name="kind_known"),
        Index("ix_me_contact_requests_email_created", "email", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=text("gen_random_uuid()")
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    who: Mapped[str | None] = mapped_column(String(40), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    learner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: S187: when the opening email went to this waitlist address. Set before
    #: the send, so nobody is sent it twice.
    opening_email_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

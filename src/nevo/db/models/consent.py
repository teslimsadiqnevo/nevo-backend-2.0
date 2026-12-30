import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base
from nevo.db.models.account import consent_type_enum
from nevo.domain.accounts.vocabulary import ConsentType
from nevo.domain.consent.vocabulary import (
    ConsentDeliveryStatus,
    ConsentNotificationKind,
    ParentContactMethod,
)

parent_contact_method_enum = Enum(
    ParentContactMethod,
    name="parent_contact_method",
    values_callable=lambda enum: [item.value for item in enum],
)
consent_delivery_status_enum = Enum(
    ConsentDeliveryStatus,
    name="consent_delivery_status",
    values_callable=lambda enum: [item.value for item in enum],
)
consent_notification_kind_enum = Enum(
    ConsentNotificationKind,
    name="consent_notification_kind",
    values_callable=lambda enum: [item.value for item in enum],
)


class ParentLink(Base):
    __tablename__ = "parent_links"
    __table_args__ = (
        UniqueConstraint(
            "student_id",
            "parent_contact",
            "contact_method",
            name="uq_parent_links_student_contact_method",
        ),
        CheckConstraint(
            "account_created = (parent_id IS NOT NULL)",
            name="account_created_matches_parent",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("schools.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    parent_name: Mapped[str] = mapped_column(String(255), nullable=False)
    parent_contact: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The staff member who added this guardian (S102, AO-075). Null for a
    #: link made before 13 Dec 2026.
    added_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    contact_method: Mapped[ParentContactMethod] = mapped_column(
        parent_contact_method_enum,
        nullable=False,
    )
    account_created: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    #: When this guardian last opened their child's learning evidence (D02b),
    #: so the screen can mark what is new since (S57).
    evidence_viewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class ConsentInvitation(Base):
    __tablename__ = "consent_invitations"
    __table_args__ = (
        UniqueConstraint(
            "token_digest",
            name="uq_consent_invitations_token_digest",
        ),
        CheckConstraint(
            "NOT (accepted_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="not_accepted_and_revoked",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    parent_link_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("parent_links.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("schools.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    #: When the parent answered no, or "not now", to everything asked. Not
    #: acceptance: the link stays live so they can come back and agree (S62).
    declined_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class ConsentInvitationItem(Base):
    __tablename__ = "consent_invitation_items"
    __table_args__ = (
        UniqueConstraint(
            "invitation_id",
            "consent_type",
            name="uq_consent_invitation_items_invitation_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    invitation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("consent_invitations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    consent_type: Mapped[ConsentType] = mapped_column(
        consent_type_enum,
        nullable=False,
    )


class ConsentNotificationOutbox(Base):
    __tablename__ = "consent_notification_outbox"
    __table_args__ = (
        UniqueConstraint(
            "invitation_id",
            "kind",
            name="uq_consent_notification_outbox_invitation_kind",
        ),
        CheckConstraint(
            "(status = 'sent') = (sent_at IS NOT NULL)",
            name="sent_status_matches_timestamp",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    #: Null for a notice that belongs to no invitation (S92).
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("consent_invitations.id", ondelete="CASCADE"),
        nullable=True,
    )
    #: The child a notice is about, so it can name them (S92).
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    contact_method: Mapped[ParentContactMethod] = mapped_column(
        parent_contact_method_enum,
        nullable=False,
    )
    destination: Mapped[str] = mapped_column(String(255), nullable=False)
    consent_url: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[ConsentNotificationKind] = mapped_column(
        consent_notification_kind_enum,
        nullable=False,
        default=ConsentNotificationKind.REQUEST,
        server_default=ConsentNotificationKind.REQUEST.value,
    )
    status: Mapped[ConsentDeliveryStatus] = mapped_column(
        consent_delivery_status_enum,
        nullable=False,
        default=ConsentDeliveryStatus.QUEUED,
        server_default=ConsentDeliveryStatus.QUEUED.value,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        nullable=False,
        default=0,
        server_default="0",
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class GuardianInvitation(Base):
    """A /me learner's nomination of a guardian, and the guardian's answer.

    /me Phase 1b. One live row per learner: changing the contact supersedes
    the old row, so a link sent to a mistyped address stops working. The
    earliest row's created_at starts the fourteen-day dormancy clock. Holds
    no school: the guardian consents from the link and no account is made.
    """

    __tablename__ = "guardian_invitations"
    __table_args__ = (
        CheckConstraint(
            "consented_at IS NULL OR guardian_name IS NOT NULL",
            name="consent_names_the_guardian",
        ),
        Index("ix_guardian_invitations_student_created", "student_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    contact: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_method: Mapped[ParentContactMethod] = mapped_column(
        parent_contact_method_enum,
        nullable=False,
    )
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    send_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The guardian said no (S206). The link stays open, so they can still agree.
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    guardian_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    guardian_contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    guardian_relationship: Mapped[str | None] = mapped_column(String(80), nullable=True)


class ConsentWithdrawLink(Base):
    """A parent's one-time link to withdraw one consent (L40, T20, S19 item 8).

    Seven days, single use, and recorded against the consent it withdraws:
    consent_record_id says which consent, used_at and parent_data_request_id
    say when it was used and which rights-log entry it made.
    """

    __tablename__ = "consent_withdraw_links"
    __table_args__ = (
        UniqueConstraint("token_digest", name="uq_consent_withdraw_links_token_digest"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    consent_record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("consent_records.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_link_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("parent_links.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    parent_data_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("parent_data_requests.id", ondelete="SET NULL"),
        nullable=True,
    )

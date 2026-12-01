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
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nevo.db.base import Base
from nevo.db.models.account import user_role_enum
from nevo.domain.accounts.vocabulary import UserRole

REVOCATION_REASONS = (
    "logout",
    "expired",
    "concurrent_login",
    "admin_revoked",
    "credential_changed",
    "user_unavailable",
)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint(
            "expires_at > created_at",
            name="expiry_after_creation",
        ),
        CheckConstraint(
            "(revoked_at IS NULL AND revocation_reason IS NULL) OR "
            "(revoked_at IS NOT NULL AND revocation_reason IS NOT NULL)",
            name="revocation_fields_consistent",
        ),
        Index("ix_auth_sessions_user_active", "user_id", "revoked_at"),
        Index(
            "uq_auth_sessions_one_active_student",
            "user_id",
            unique=True,
            postgresql_where=text("role = 'student' AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    role: Mapped[UserRole] = mapped_column(user_role_enum, nullable=False)
    token_digest: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    revocation_reason: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    replaced_by_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("auth_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: T18: "iPhone", "Safari". Worked out at sign-in; the header is not kept.
    device: Mapped[str | None] = mapped_column(String(40), nullable=True)
    browser: Mapped[str | None] = mapped_column(String(40), nullable=True)


class AuthLoginAttempt(Base):
    __tablename__ = "auth_login_attempts"
    __table_args__ = (
        Index(
            "ix_auth_login_attempts_identity_occurred",
            "identity_digest",
            "occurred_at",
        ),
        Index(
            "ix_auth_login_attempts_ip_occurred",
            "ip_digest",
            "occurred_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    identity_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    ip_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class AuthAuditEvent(Base):
    __tablename__ = "auth_audit_events"
    __table_args__ = (
        Index(
            "ix_auth_audit_events_user_occurred",
            "user_id",
            "occurred_at",
        ),
        Index("ix_auth_audit_events_type_occurred", "event_type", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("auth_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    identity_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict[str, str] | None] = mapped_column(JSONB, nullable=True)


class ParentLoginCode(Base):
    """A short-lived code sent to the contact a school holds for a parent.

    Stored as a digest. A readable column here would be a list of live
    credentials for every parent using the product.
    """

    __tablename__ = "parent_login_codes"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="parent_login_code_attempts_valid"),
        Index("ix_parent_login_codes_contact_created", "contact", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    contact: Mapped[str] = mapped_column(String(255), nullable=False)
    code_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class EmailConfirmation(Base):
    """An outstanding request to prove an address belongs to its owner.

    Rows are kept after they are used or replaced, rather than deleted: a
    person following a link from an old email has to be told their link was
    replaced, and a row that is gone cannot tell them anything.
    """

    __tablename__ = "email_confirmations"
    __table_args__ = (Index("ix_email_confirmations_user_created", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: The address this link confirms, kept beside the user's own so a change
    #: of address cannot rewrite what an already-sent link was for.
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    token_digest: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    #: Set when a newer link replaced this one, which is how a corrected
    #: address invalidates the email sent to the wrong one.
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

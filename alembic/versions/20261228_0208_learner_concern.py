"""Whether what a learner typed may be about harm, and the sealed record of it.

0208, 28 December 2026. Lydia's answers of 28 and 29 December. The branch
single-parent-permission also follows 0206: whichever merges second is pointed
at the other.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261228_0208"
down_revision: str | Sequence[str] | None = "20261228_0206"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _time(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def _record() -> sa.Column:
    return sa.Column(
        "record_id",
        sa.Uuid(),
        sa.ForeignKey("safeguarding_records.id", ondelete="CASCADE"),
        nullable=False,
    )


def _reviewer(*, nullable: bool = False) -> sa.Column:
    return sa.Column(
        "reviewer_id",
        sa.Uuid(),
        sa.ForeignKey("safeguarding_reviewers.id", ondelete="SET NULL" if nullable else "CASCADE"),
        nullable=nullable,
    )


def upgrade() -> None:
    op.add_column("content_safety_events", sa.Column("concern", sa.String(20), nullable=True))
    # No foreign key to the event or the child: the record outlives both.
    op.create_table(
        "safeguarding_records",
        _id(),
        sa.Column("event_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("concern", sa.String(20), nullable=False),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        _time("stored_at", nullable=True),
        _time("opened_at", nullable=True),
        _time("created_at", now=True),
        _time("expires_at"),
    )
    op.create_index("ix_safeguarding_records_created_at", "safeguarding_records", ["created_at"])
    op.create_table(
        "safeguarding_reviewers",
        _id(),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        _time("created_at", now=True),
    )
    op.create_table(
        "safeguarding_openings",
        _id(),
        _record(),
        _reviewer(nullable=True),
        sa.Column("reviewer_name", sa.String(120), nullable=False),
        _time("opened_at", now=True),
    )
    op.create_index("ix_safeguarding_openings_record_id", "safeguarding_openings", ["record_id"])
    op.create_table(
        "safeguarding_alerts",
        _id(),
        _record(),
        _reviewer(),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        _time("sent_at", now=True),
        sa.UniqueConstraint(
            "record_id", "reviewer_id", "channel", "round", name="uq_safeguarding_alerts_once"
        ),
    )
    op.create_table(
        "safeguarding_devices",
        _id(),
        _reviewer(),
        sa.Column("endpoint", sa.Text(), nullable=False, unique=True),
        _time("created_at", now=True),
    )
    op.create_table(
        "safeguarding_sign_ins",
        _id(),
        _reviewer(),
        sa.Column("code_digest", sa.String(64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("token_digest", sa.String(64), nullable=True, unique=True),
        _time("expires_at"),
        _time("created_at", now=True),
    )


def downgrade() -> None:
    for table in ("sign_ins", "devices", "alerts", "openings", "reviewers", "records"):
        op.drop_table(f"safeguarding_{table}")
    op.drop_column("content_safety_events", "concern")

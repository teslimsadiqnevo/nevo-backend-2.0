"""The withdrawal and paper-form notices to parents (S92).

Revision ID: 20261213_0177
Revises: 20261213_0176
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0177"
down_revision: str | Sequence[str] | None = "20261213_0176"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE consent_notification_kind ADD VALUE IF NOT EXISTS 'withdrawal_notice'")
    op.execute("ALTER TYPE consent_notification_kind ADD VALUE IF NOT EXISTS 'written_notice'")
    op.alter_column("consent_notification_outbox", "invitation_id", nullable=True)
    op.add_column(
        "consent_notification_outbox",
        sa.Column(
            "student_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.execute("DELETE FROM consent_notification_outbox WHERE invitation_id IS NULL")
    op.drop_column("consent_notification_outbox", "student_id")
    op.alter_column("consent_notification_outbox", "invitation_id", nullable=False)

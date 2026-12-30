"""A guardian's no, a stop on adjusting lessons, and consent kept after an account.

S206, S196 and S195 (3). Held on the branch waits-on-lydia until she answers.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261230_0211"
down_revision: str | Sequence[str] | None = "20261230_0210"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("guardian_invitations", sa.Column("declined_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("adjustments_stopped_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("adjustments_stopped_by_name", sa.String(255)))
    op.create_table(
        "kept_consents",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("child_id", sa.Uuid(), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=True),
        sa.Column("child_name", sa.String(255), nullable=True),
        sa.Column("consent_type", sa.String(40), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("given_by_name", sa.String(255), nullable=True),
        sa.Column("relationship", sa.String(80), nullable=True),
        sa.Column("given_via", sa.String(40), nullable=True),
        sa.Column("given_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("signed_on", sa.Date(), nullable=True),
        sa.Column("notice_version", sa.String(40), nullable=True),
        sa.Column("last_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("evidence_storage_path", sa.Text(), nullable=True),
        sa.Column("account_closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("child_id", "consent_type", name="uq_kept_consents_child_type"),
    )
    op.create_index("ix_kept_consents_account_closed_at", "kept_consents", ["account_closed_at"])


def downgrade() -> None:
    op.drop_table("kept_consents")
    op.drop_column("users", "adjustments_stopped_by_name")
    op.drop_column("users", "adjustments_stopped_at")
    op.drop_column("guardian_invitations", "declined_at")

"""When an admin has seen a resolved date check (S126).

Revision ID: 20261213_0176
Revises: 20261213_0175
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0176"
down_revision: str | Sequence[str] | None = "20261213_0175"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("age_checks", sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "age_checks",
        sa.Column(
            "seen_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("age_checks", "seen_by_user_id")
    op.drop_column("age_checks", "seen_at")

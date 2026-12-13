"""Who added each guardian (S102, AO-075).

Revision ID: 20261213_0178
Revises: 20261213_0177
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0178"
down_revision: str | Sequence[str] | None = "20261213_0177"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "parent_links",
        sa.Column(
            "added_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("parent_links", "added_by_user_id")

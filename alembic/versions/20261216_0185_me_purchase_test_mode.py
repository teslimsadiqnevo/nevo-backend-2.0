"""Tag a /me purchase made in Paystack's test mode, so it is never revenue.

Revision ID: 20261216_0185
Revises: 20261216_0184
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261216_0185"
down_revision: str | Sequence[str] | None = "20261216_0184"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "me_purchases",
        sa.Column("test_mode", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("me_purchases", "test_mode")

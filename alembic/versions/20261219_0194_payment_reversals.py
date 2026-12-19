"""S97: a reversed payment reopens its invoice with fourteen days' access.

Revision ID: 20261219_0194
Revises: 20261217_0193
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261219_0194"
down_revision: str | Sequence[str] | None = "20261217_0193"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("invoices", sa.Column("access_until", sa.Date(), nullable=True))
    op.add_column(
        "payment_transactions",
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("payment_transactions", "reversed_at")
    op.drop_column("invoices", "access_until")
    op.drop_column("invoices", "reopened_at")

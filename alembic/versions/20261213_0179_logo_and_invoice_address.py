"""A school's logo, and the billing address an invoice was issued to (S102).

Revision ID: 20261213_0179
Revises: 20261213_0178
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261213_0179"
down_revision: str | Sequence[str] | None = "20261213_0178"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "school_logos",
        sa.Column(
            "school_id",
            sa.Uuid(),
            sa.ForeignKey("schools.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("media_type", sa.String(40), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.add_column(
        "invoices",
        sa.Column("billing_address_at_issue", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("invoices", "billing_address_at_issue")
    op.drop_table("school_logos")

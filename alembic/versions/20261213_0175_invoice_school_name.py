"""An invoice keeps the school's name as issued (S66).

Revision ID: 20261213_0175
Revises: 20261212_0174
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0175"
down_revision: str | Sequence[str] | None = "20261212_0174"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("school_name_at_issue", sa.String(250), nullable=True))
    # Existing invoices take today's name: the name at issue was never kept,
    # and today's is what their PDFs already show. From here a rename no
    # longer reaches them.
    op.execute(
        "UPDATE invoices SET school_name_at_issue = schools.name "
        "FROM schools WHERE schools.id = invoices.school_id"
    )


def downgrade() -> None:
    op.drop_column("invoices", "school_name_at_issue")

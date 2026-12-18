"""A staff note on a draft report records when it was last edited (S93).

Revision ID: 20261217_0190
Revises: 20261217_0189
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261217_0190"
down_revision: str | None = "20261217_0189"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "export_annotations",
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("export_annotations", "edited_at")

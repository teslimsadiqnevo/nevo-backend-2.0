"""When a guardian last opened their child's learning evidence (S57).

0162, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0162"
down_revision = "20261201_0161"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "parent_links",
        sa.Column("evidence_viewed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("parent_links", "evidence_viewed_at")

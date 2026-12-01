"""Onboarding remembers each uploaded file's name and row count.

L23 (S19), 1 December 2026: the staff import screen shows which file it read
and how many rows it had. Kept per kind on the onboarding record.

0165, 1 December 2026.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261201_0165"
down_revision = "20261201_0164"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "school_onboardings",
        sa.Column("imports", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("school_onboardings", "imports")

"""When each stage of an upload began, for the time estimate.

Revision ID: 20261216_0183
Revises: 20261215_0182
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261216_0183"
down_revision: str | Sequence[str] | None = "20261215_0182"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "upload_jobs",
        sa.Column("stage_times", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("upload_jobs", "stage_times")

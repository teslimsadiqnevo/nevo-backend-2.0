"""Keep how long each finished upload run took (upload_timings).

Revision ID: 20261216_0184
Revises: 20261216_0183
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261216_0184"
down_revision: str | Sequence[str] | None = "20261216_0183"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "upload_timings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "upload_id",
            sa.Uuid(),
            sa.ForeignKey("upload_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("for_me", sa.Boolean(), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("outcome", sa.String(10), nullable=False),
        sa.Column("run_number", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("total_seconds", sa.Float(), nullable=False),
        sa.Column("stage_seconds", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("estimated_seconds", sa.Integer(), nullable=True),
        sa.Column("source_bytes", sa.Integer(), nullable=True),
        sa.Column("page_total", sa.Integer(), nullable=True),
        sa.Column("section_count", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_upload_timings_upload_id", "upload_timings", ["upload_id"])


def downgrade() -> None:
    op.drop_index("ix_upload_timings_upload_id", table_name="upload_timings")
    op.drop_table("upload_timings")

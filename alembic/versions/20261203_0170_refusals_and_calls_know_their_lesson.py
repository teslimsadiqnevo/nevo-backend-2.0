"""Refusals and model calls know their lesson, including a first upload's.

Lydia, 2 Dec: tag refusals with their lesson, or there is no cost per lesson
and no refusal rate per subject. A first upload's parse runs before its lesson
is saved, so its calls record the upload, and saving the lesson stamps the
lesson id on them. Indexes for reading refusals by lesson and by upload.

0170, 3 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261203_0170"
down_revision = "20261203_0169"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_gateway_calls", sa.Column("upload_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_ai_gateway_calls_upload",
        "ai_gateway_calls",
        ["upload_id"],
        postgresql_where=sa.text("upload_id IS NOT NULL"),
    )
    op.create_index(
        "ix_content_safety_events_lesson",
        "content_safety_events",
        [sa.text("(lesson_context->>'lesson_id')")],
        postgresql_where=sa.text("lesson_context->>'lesson_id' IS NOT NULL"),
    )
    op.create_index(
        "ix_content_safety_events_upload",
        "content_safety_events",
        [sa.text("(lesson_context->>'upload_id')")],
        postgresql_where=sa.text("lesson_context->>'upload_id' IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_content_safety_events_upload", table_name="content_safety_events")
    op.drop_index("ix_content_safety_events_lesson", table_name="content_safety_events")
    op.drop_index("ix_ai_gateway_calls_upload", table_name="ai_gateway_calls")
    op.drop_column("ai_gateway_calls", "upload_id")

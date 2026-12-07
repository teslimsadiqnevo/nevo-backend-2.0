"""Media records know their lesson.

Lydia, 7 Dec: images are the largest AI cost and their records reached no
lesson, so no per-lesson or per-student cost could include them. A lesson
only, never a learner: media is made once per lesson and shared. Rows from
before this stay unattributed; matching them by time would be a guess.

0172, 7 December 2026.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261207_0172"
down_revision: str | Sequence[str] | None = "20261203_0171"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("media_usage_events", sa.Column("lesson_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_media_usage_lesson",
        "media_usage_events",
        ["lesson_id"],
        postgresql_where=sa.text("lesson_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_media_usage_lesson", table_name="media_usage_events")
    op.drop_column("media_usage_events", "lesson_id")

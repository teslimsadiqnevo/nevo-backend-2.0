"""A teacher's note on a child's returned paper work (S113).

Revision ID: 20261213_0180
Revises: 20261213_0179
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261213_0180"
down_revision: str | Sequence[str] | None = "20261213_0179"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("paper_work_evidence", sa.Column("teacher_note", sa.Text(), nullable=True))
    op.add_column(
        "paper_work_evidence",
        sa.Column(
            "teacher_note_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "paper_work_evidence",
        sa.Column("teacher_note_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("paper_work_evidence", "teacher_note_at")
    op.drop_column("paper_work_evidence", "teacher_note_by_user_id")
    op.drop_column("paper_work_evidence", "teacher_note")

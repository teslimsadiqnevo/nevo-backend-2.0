"""Missing lesson parts are filled in: new repair kinds, and media made again.

Revision ID: 20270102_0216
Revises: 20270101_0215
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20270102_0216"
down_revision: str | Sequence[str] | None = "20270101_0215"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_lesson_repairs_kind_known"
BEFORE = "kind IN ('calculation_steps', 'raw_text')"
AFTER = "kind IN ('calculation_steps', 'raw_text', 'reading_versions', 'check_help', 'practice')"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "lesson_repairs", type_="check")
    op.create_check_constraint(op.f(NAME), "lesson_repairs", AFTER)
    op.add_column(
        "deferred_lesson_media", sa.Column("refilled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "deferred_lesson_media",
        sa.Column("refills", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("deferred_lesson_media", "refills")
    op.drop_column("deferred_lesson_media", "refilled_at")
    op.execute("DELETE FROM lesson_repairs WHERE kind NOT IN ('calculation_steps', 'raw_text')")
    op.drop_constraint(op.f(NAME), "lesson_repairs", type_="check")
    op.create_check_constraint(op.f(NAME), "lesson_repairs", BEFORE)

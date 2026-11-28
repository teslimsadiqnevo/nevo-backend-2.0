"""A /me check is traced too.

The harness spec (section 2) asks for a trace of every lesson, check and
adaptation. 0158 covered lessons and adaptations; this lets a check's
verdict in as a fourth kind.

0159, 28 November 2026.
"""

from alembic import op

revision = "20261128_0159"
down_revision = "20261128_0158"
branch_labels = None
depends_on = None

TABLE = "decision_traces"
NAME = "kind_known"


def upgrade() -> None:
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(
        NAME, TABLE, "kind IN ('lesson_start', 'lesson_prepared', 'adaptation', 'check')"
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM {TABLE} WHERE kind = 'check'")
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(
        NAME, TABLE, "kind IN ('lesson_start', 'lesson_prepared', 'adaptation')"
    )

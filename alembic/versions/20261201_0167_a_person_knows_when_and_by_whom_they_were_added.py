"""An account knows which administrator added it.

S31, 1 December 2026: the student record shows who added the child. It was
never kept, so every existing account stays null rather than being given a
guess. (The enrolment date is users.created_at, which has always been kept.)

0167, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0167"
down_revision = "20261201_0166"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "added_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "added_by_user_id")

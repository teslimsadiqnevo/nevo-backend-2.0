"""Who opened a safeguarding entry, and when (S213).

0208 is held for the safeguarding branch, whose migration is pointed here when
it merges.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261230_0210"
down_revision: str | Sequence[str] | None = "20261229_0209"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "safety_event_openings",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("opened_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("opened_by_name", sa.String(255), nullable=False),
        sa.Column("place", sa.String(16), nullable=False),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["event_id"], ["content_safety_events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["opened_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_safety_event_openings_event_id", "safety_event_openings", ["event_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_safety_event_openings_event_id", table_name="safety_event_openings")
    op.drop_table("safety_event_openings")

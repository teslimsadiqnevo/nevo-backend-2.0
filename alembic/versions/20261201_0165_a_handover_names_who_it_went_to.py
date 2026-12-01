"""A Learning Support hand-over names who it went to.

S41, 1 December 2026. A hand-over to one named holder ends the outgoing
grant with handed_over and, now, the person it was handed to.

0165, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0165"
down_revision = "20261201_0164"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "learning_support_grants",
        sa.Column(
            "handed_over_to_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("learning_support_grants", "handed_over_to_user_id")

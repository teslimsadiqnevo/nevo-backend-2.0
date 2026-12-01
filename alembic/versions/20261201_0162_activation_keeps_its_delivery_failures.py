"""Activation keeps what it could not send, and how much it did.

S53, 1 December 2026. Activation reported failed teacher invitations and
parent consent requests only in its own response, as sentences, so a school
that left the screen never saw them again. The onboarding record now keeps
each failure as {kind, userId, name}, and the counts sent.

0162, 1 December 2026.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261201_0162"
down_revision = "20261201_0161"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "school_onboardings",
        sa.Column(
            "delivery_failures", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
    )
    op.add_column(
        "school_onboardings", sa.Column("teacher_invitations_sent", sa.Integer(), nullable=True)
    )
    op.add_column(
        "school_onboardings", sa.Column("parent_requests_sent", sa.Integer(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("school_onboardings", "parent_requests_sent")
    op.drop_column("school_onboardings", "teacher_invitations_sent")
    op.drop_column("school_onboardings", "delivery_failures")

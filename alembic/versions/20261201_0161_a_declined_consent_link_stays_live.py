"""A parent's decline is recorded on the link without using it up (S62).

Completing a consent request with nothing granted used to set accepted_at,
which spent the link and made the parent page read the still-pending record
as confirmed. declined_at records the answer instead; accepted_at is left for
a parent who actually agreed to something.

Links already spent by a decline are reopened: accepted, and every record
they asked about still pending (a grant sets CONFIRMED, so a pending record
after acceptance means nothing was granted). Withdrawn records are left
alone; that parent did agree once.

0161, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0161"
down_revision = "20261130_0160"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "consent_invitations",
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE consent_invitations AS ci
        SET declined_at = ci.accepted_at, accepted_at = NULL
        WHERE ci.accepted_at IS NOT NULL
          AND ci.revoked_at IS NULL
          AND NOT EXISTS (
            SELECT 1
            FROM consent_invitation_items AS item
            JOIN consent_records AS record
              ON record.subject_user_id = ci.student_id
             AND record.consent_type = item.consent_type
            WHERE item.invitation_id = ci.id
              AND record.status <> 'pending'
          )
        """
    )


def downgrade() -> None:
    op.drop_column("consent_invitations", "declined_at")

"""The weekly notice and safeguarding get notification categories of their own.

S45 and S24, 1 December 2026. attention_summary (the teachers' weekly notice)
moves from attention to weekly_summary, which the settings screen's "Weekly
summary" switch governs (L109). safeguarding_flag moves from attention to
safeguarding.

Stored rows are relabelled so the email worker, which joins preferences on
notifications.category, matches them to the new switch. A user who had muted
attention had, until today, muted both of these too; their attention row is
copied to the two new categories so nobody starts receiving what they had
turned off. Anyone without an attention row keeps the default (on).

0163, 1 December 2026.
"""

from alembic import op

revision = "20261201_0163"
down_revision = "20261201_0162"
branch_labels = None
depends_on = None

MOVES = (("attention_summary", "weekly_summary"), ("safeguarding_flag", "safeguarding"))


def upgrade() -> None:
    for kind, category in MOVES:
        op.execute(f"UPDATE notifications SET category = '{category}' WHERE type = '{kind}'")
        op.execute(
            "INSERT INTO notification_preferences (user_id, category, in_app, email) "
            f"SELECT user_id, '{category}', in_app, email FROM notification_preferences "
            "WHERE category = 'attention' "
            "ON CONFLICT ON CONSTRAINT uq_notification_preferences_user_category DO NOTHING"
        )


def downgrade() -> None:
    for kind, category in MOVES:
        op.execute(f"UPDATE notifications SET category = 'attention' WHERE type = '{kind}'")
        op.execute(f"DELETE FROM notification_preferences WHERE category = '{category}'")

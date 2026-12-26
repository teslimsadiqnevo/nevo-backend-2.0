"""When the waitlist's opening email went to each address (S187).

0203, 26 December 2026.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261226_0203"
down_revision: str | Sequence[str] | None = "20261224_0202"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "me_contact_requests",
        sa.Column("opening_email_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("me_contact_requests", "opening_email_at")

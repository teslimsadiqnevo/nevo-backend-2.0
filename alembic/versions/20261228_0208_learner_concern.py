"""Whether what a /me learner typed may be about harm, which no parent is told.

0208, 28 December 2026. Lydia's answers of the same day. The branch
single-parent-permission also follows 0206: whichever merges second is pointed
at the other.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261228_0208"
down_revision: str | Sequence[str] | None = "20261228_0206"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("content_safety_events", sa.Column("concern", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("content_safety_events", "concern")

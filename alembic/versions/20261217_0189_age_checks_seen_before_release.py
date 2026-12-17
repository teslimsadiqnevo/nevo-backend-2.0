"""Date checks resolved before 0176 count as seen (S136).

0176 added seen_at with no backfill, so every hold that lifted before it
read as unseen and showed the "account has started" card until an admin
opened that child, however long ago it lifted. Those are marked seen at
the time they were resolved; holds that lift from 0176's release on
(6b329bf, live 13 Dec 2026 19:18 UTC) are left as they are.

The downgrade does not unset them: nothing tells a backfilled row from one
an admin opened, and losing a real "seen" is worse than keeping these.

Revision ID: 20261217_0189
Revises: 20261217_0188
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261217_0189"
down_revision: str | Sequence[str] | None = "20261217_0188"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RELEASED = "2026-12-13 19:18:00+00"
BACKFILL = sa.text(
    "UPDATE age_checks SET seen_at = resolved_at "
    "WHERE seen_at IS NULL AND resolved_at IS NOT NULL "
    "AND resolved_at < CAST(:released AS timestamptz)"
).bindparams(released=RELEASED)


def upgrade() -> None:
    op.execute(BACKFILL)


def downgrade() -> None:
    pass

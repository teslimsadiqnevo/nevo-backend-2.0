"""A signed-in session says which device and browser it is on.

T18, 1 December 2026: the sessions list shows "iPhone, Safari" against each
session so a person can tell theirs apart and sign one out. Only that short
description is kept, worked out from the User-Agent at sign-in; the header
itself is not stored. Sessions from before this stay null.

0168, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0168"
down_revision = "20261201_0167"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_sessions", sa.Column("device", sa.String(40), nullable=True))
    op.add_column("auth_sessions", sa.Column("browser", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("auth_sessions", "browser")
    op.drop_column("auth_sessions", "device")

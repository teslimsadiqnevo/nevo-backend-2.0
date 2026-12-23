"""engine_settings: numbers the engine reads that move without a deploy.

First used for the format thresholds (Lydia, 23 Dec). No row means the
defaults in nevo.intelligence.format_memory.

0196, 23 December 2026.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261223_0196"
down_revision: str | Sequence[str] | None = "20261220_0195"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "engine_settings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_engine_settings_key_id", "engine_settings", ["key", "id"])


def downgrade() -> None:
    op.drop_index("ix_engine_settings_key_id", table_name="engine_settings")
    op.drop_table("engine_settings")

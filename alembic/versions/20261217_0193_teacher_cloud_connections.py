"""S118: a teacher's own Drive or OneDrive connection.

Revision ID: 20261217_0193
Revises: 20261217_0192
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261217_0193"
down_revision: str | Sequence[str] | None = "20261217_0192"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "teacher_cloud_connections",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=False),
        sa.Column(
            "provider",
            postgresql.ENUM(name="sso_provider", create_type=False),
            nullable=False,
        ),
        sa.Column("state_digest", sa.String(length=64), nullable=True),
        sa.Column("state_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credential_ciphertext", sa.Text(), nullable=True),
        sa.Column("account_email", sa.String(length=255), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_teacher_cloud_connections_user_provider",
        "teacher_cloud_connections",
        ["user_id", "provider"],
        unique=True,
    )
    op.create_index(
        "ix_teacher_cloud_connections_state", "teacher_cloud_connections", ["state_digest"]
    )


def downgrade() -> None:
    op.drop_index("ix_teacher_cloud_connections_state", table_name="teacher_cloud_connections")
    op.drop_index(
        "uq_teacher_cloud_connections_user_provider", table_name="teacher_cloud_connections"
    )
    op.drop_table("teacher_cloud_connections")

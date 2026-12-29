"""What a school agreed to by paying (S201).

0208 is held for the safeguarding branch, whose migration is pointed here when
it merges.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261229_0209"
down_revision: str | Sequence[str] | None = "20261228_0207"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "school_agreements",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=False),
        sa.Column("document", sa.String(40), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("accepted_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["school_id"], ["schools.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["accepted_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "school_id",
            "document",
            "version",
            name="uq_school_agreements_school_document_version",
        ),
    )


def downgrade() -> None:
    op.drop_table("school_agreements")

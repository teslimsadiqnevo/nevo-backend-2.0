"""A parent's withdraw link: seven days, single use, against its consent (L40).

S19 item 8 / T20. One row per link; the token is stored only as its digest.

0163, 1 December 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261201_0163"
down_revision = "20261201_0162"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consent_withdraw_links",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("token_digest", sa.String(64), nullable=False),
        sa.Column(
            "consent_record_id",
            sa.Uuid(),
            sa.ForeignKey("consent_records.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parent_link_id",
            sa.Uuid(),
            sa.ForeignKey("parent_links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "parent_data_request_id",
            sa.Uuid(),
            sa.ForeignKey("parent_data_requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("token_digest", name="uq_consent_withdraw_links_token_digest"),
    )
    op.create_index(
        "ix_consent_withdraw_links_consent_record_id",
        "consent_withdraw_links",
        ["consent_record_id"],
    )
    op.create_index(
        "ix_consent_withdraw_links_parent_link_id", "consent_withdraw_links", ["parent_link_id"]
    )


def downgrade() -> None:
    op.drop_table("consent_withdraw_links")

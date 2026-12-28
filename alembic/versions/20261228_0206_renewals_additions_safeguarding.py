"""/me renewals and VAT, invoices for added students, and who was told of a child at risk.

0206, 28 December 2026. Lydia's answers of the same day.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261228_0206"
down_revision: str | Sequence[str] | None = "20261227_0205"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.func.now()


def upgrade() -> None:
    op.add_column(
        "me_purchases", sa.Column("vat_minor", sa.Integer(), nullable=False, server_default="0")
    )
    for name in ("renews", "automatic"):
        op.add_column(
            "me_purchases",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )
    op.create_table(
        "me_renewals",
        sa.Column(
            "learner_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tier_key", sa.String(20), nullable=False),
        sa.Column("authorization_code", sa.String(200), nullable=False),
        sa.Column("authorization_email", sa.String(255), nullable=False),
        sa.Column("card_brand", sa.String(40), nullable=True),
        sa.Column("card_last_four", sa.String(4), nullable=False),
        sa.Column("test_mode", sa.Boolean(), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.add_column(
        "invoices",
        sa.Column("billed_student_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "invoices",
        sa.Column(
            "adds_to_invoice_id",
            sa.Uuid(),
            sa.ForeignKey("invoices.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_table(
        "safeguarding_notices",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "event_id",
            sa.Uuid(),
            sa.ForeignKey("content_safety_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column(
            "recipient_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("recipient_name", sa.String(250), nullable=True),
        sa.Column(
            "notification_id",
            sa.Uuid(),
            sa.ForeignKey("notifications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.create_index(
        "uq_safeguarding_notices_event_recipient",
        "safeguarding_notices",
        ["event_id", "recipient_user_id"],
        unique=True,
        postgresql_where=sa.text("recipient_user_id IS NOT NULL"),
    )
    op.create_index(
        "uq_safeguarding_notices_event_nobody",
        "safeguarding_notices",
        ["event_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'nobody_to_tell'"),
    )


def downgrade() -> None:
    op.drop_table("safeguarding_notices")
    op.drop_column("invoices", "adds_to_invoice_id")
    op.drop_column("invoices", "billed_student_ids")
    op.drop_table("me_renewals")
    for name in ("automatic", "renews", "vat_minor"):
        op.drop_column("me_purchases", name)

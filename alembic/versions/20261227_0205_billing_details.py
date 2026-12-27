"""Who receives the invoices, and the school's own references (S97).

0205, 27 December 2026.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261227_0205"
down_revision: str | Sequence[str] | None = "20261227_0204"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("billing_contacts", sa.Column("name", sa.String(200), nullable=True))
    op.add_column("billing_contacts", sa.Column("role", sa.String(120), nullable=True))
    # Everybody listed today is sent everything, so that is what they stay on.
    op.add_column(
        "billing_contacts",
        sa.Column("receives", sa.String(20), nullable=False, server_default="every_invoice"),
    )
    op.create_check_constraint(
        "billing_contact_receives_known",
        "billing_contacts",
        "receives IN ('every_invoice', 'attention_only')",
    )
    op.add_column("schools", sa.Column("purchase_order_number", sa.String(80), nullable=True))
    op.add_column("schools", sa.Column("purchase_order_valid_until", sa.Date(), nullable=True))
    op.add_column("schools", sa.Column("tax_identification_number", sa.String(60), nullable=True))


def downgrade() -> None:
    for column in (
        "tax_identification_number",
        "purchase_order_valid_until",
        "purchase_order_number",
    ):
        op.drop_column("schools", column)
    op.drop_constraint("billing_contact_receives_known", "billing_contacts", type_="check")
    for column in ("receives", "role", "name"):
        op.drop_column("billing_contacts", column)

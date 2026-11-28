"""Seeded accounts are marked, and reports read views that leave them out.

The /me scenario harness (28 Nov 2026, section 5) seeds named test learners
into production, because there is no staging. Its warning: two fixture
invoices from the E2E tenant (scripts/seed_e2e_tenant.py, school NEVO-E2E,
one paid and one pending) were sitting in revenue reporting.

schools.synthetic, users.synthetic
    Seeded rows. Default false; only the seeder sets them.
users CHECK synthetic_address_reserved
    A synthetic user's email is null or under a reserved TLD (.test,
    .example, .invalid, .localhost), so a seeded account cannot hold a real
    inbox.
schema reporting
    One view per table a report sums or counts, with synthetic schools and
    users removed. Reporting reads these, so a report cannot include seeded
    data by forgetting a filter. The E2E tenant's two invoices drop out of
    reporting.invoices here.

Backfill: the E2E tenant (school_code NEVO-E2E) and its users are synthetic,
as is any individual account already on a reserved address. A NEVO-E2E user
on a real address is left unmarked rather than failing the migration.

0157, 28 November 2026.
"""

import sqlalchemy as sa

from alembic import op

revision = "20261128_0157"
down_revision = "20261128_0156"
branch_labels = None
depends_on = None

RESERVED = " OR ".join(
    f"lower(email) LIKE '%{tld}'" for tld in (".test", ".example", ".invalid", ".localhost")
)

#: name: SELECT body. Each removes synthetic rows by its owner.
VIEWS = {
    "schools": "SELECT * FROM public.schools WHERE NOT synthetic",
    "users": (
        "SELECT u.* FROM public.users u "
        "LEFT JOIN public.schools s ON s.id = u.school_id "
        "WHERE NOT u.synthetic AND NOT coalesce(s.synthetic, false)"
    ),
    "contracts": (
        "SELECT c.* FROM public.contracts c JOIN public.schools s ON s.id = c.school_id "
        "WHERE NOT s.synthetic"
    ),
    "invoices": (
        "SELECT i.* FROM public.invoices i JOIN public.schools s ON s.id = i.school_id "
        "WHERE NOT s.synthetic"
    ),
    "billing_ledger": (
        "SELECT l.* FROM public.billing_ledger l "
        "JOIN public.invoices i ON i.id = l.invoice_id "
        "JOIN public.schools s ON s.id = i.school_id WHERE NOT s.synthetic"
    ),
    "payment_transactions": (
        "SELECT p.* FROM public.payment_transactions p "
        "JOIN public.schools s ON s.id = p.school_id WHERE NOT s.synthetic"
    ),
    "me_purchases": (
        "SELECT m.* FROM public.me_purchases m JOIN public.users u ON u.id = m.learner_id "
        "WHERE NOT u.synthetic"
    ),
}


def upgrade() -> None:
    for table in ("schools", "users"):
        op.add_column(
            table,
            sa.Column("synthetic", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    op.execute("UPDATE schools SET synthetic = true WHERE school_code = 'NEVO-E2E'")
    op.execute(
        f"""
        UPDATE users SET synthetic = true
        WHERE (email IS NULL OR {RESERVED})
          AND (
            school_id IN (SELECT id FROM schools WHERE synthetic)
            OR (account_type = 'individual' AND email IS NOT NULL)
          )
        """
    )
    op.create_check_constraint(
        "synthetic_address_reserved",
        "users",
        f"NOT synthetic OR email IS NULL OR {RESERVED}",
    )
    op.execute("CREATE SCHEMA IF NOT EXISTS reporting")
    for name, body in VIEWS.items():
        op.execute(f"CREATE VIEW reporting.{name} AS {body}")


def downgrade() -> None:
    for name in reversed(list(VIEWS)):
        op.execute(f"DROP VIEW IF EXISTS reporting.{name}")
    op.execute("DROP SCHEMA IF EXISTS reporting")
    op.drop_constraint("synthetic_address_reserved", "users", type_="check")
    for table in ("users", "schools"):
        op.drop_column(table, "synthetic")

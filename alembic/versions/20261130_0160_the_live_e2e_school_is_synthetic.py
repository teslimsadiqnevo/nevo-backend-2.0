"""The E2E school on production is synthetic, so its invoices leave reporting.

0157 marked the E2E tenant by school_code NEVO-E2E, the code the seed script
uses by default. On production the tenant was made with another code: D6AM,
"E2E Test Academy (not a customer)". It matched nothing, and its three
invoices (one paid, two pending) stayed in reporting.invoices. Lydia caught
it on 30 November.

Matched on both code and name, so a real school that one day holds the code
D6AM elsewhere is never marked. Its users are marked only where their
address is reserved, as in 0157; reporting already drops every row of a
synthetic school.

0160, 30 November 2026.
"""

from alembic import op

revision = "20261130_0160"
down_revision = "20261128_0159"
branch_labels = None
depends_on = None

SCHOOL = "school_code = 'D6AM' AND name = 'E2E Test Academy (not a customer)'"
#: The same test as 0157's synthetic_address_reserved check.
RESERVED = (
    "(email IS NULL OR "
    + " OR ".join(
        f"lower(email) LIKE '%{tld}'" for tld in (".test", ".example", ".invalid", ".localhost")
    )
    + ")"
)


def upgrade() -> None:
    op.execute(f"UPDATE schools SET synthetic = true WHERE {SCHOOL}")
    op.execute(
        f"UPDATE users SET synthetic = true WHERE {RESERVED} "
        f"AND school_id IN (SELECT id FROM schools WHERE {SCHOOL})"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE users SET synthetic = false "
        f"WHERE school_id IN (SELECT id FROM schools WHERE {SCHOOL})"
    )
    op.execute(f"UPDATE schools SET synthetic = false WHERE {SCHOOL}")

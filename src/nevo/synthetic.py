"""Seeded test data, kept apart from real data by construction.

The /me scenario harness (Nevo_Me_Scenario_Harness_Spec, 28 Nov 2026, section
5) puts named test learners into any state on demand, and there is no staging
environment, so they live in the production database beside real learners.
The warning it cites: two fixture invoices from the E2E tenant were sitting in
revenue reporting because test data and real data shared a path.

So the separation is structural, not a convention someone has to remember:

- ``schools.synthetic`` and ``users.synthetic`` mark seeded rows. They default
  to false and only the seeder sets them.
- A synthetic user can only hold an address under a reserved top-level domain
  (RFC 2606: .test, .example, .invalid, .localhost), enforced by a database
  CHECK, so a seeded account cannot be pointed at a real inbox.
- The mailer refuses every reserved address, and a synthetic learner cannot
  name a guardian outside one, so nothing seeded reaches a real person.
- A synthetic learner cannot open a checkout against a live Paystack key.
- Reports read the ``reporting`` schema, whose views have synthetic rows
  removed (migration 20261128_0157). A report built there cannot include them.
"""

from __future__ import annotations

RESERVED_TLDS = (".test", ".example", ".invalid", ".localhost")

#: The SQL twin of is_reserved_address, used by the users CHECK constraint.
RESERVED_ADDRESS_SQL = " OR ".join(f"lower(email) LIKE '%{tld}'" for tld in RESERVED_TLDS)


def is_reserved_address(address: str | None) -> bool:
    """Whether an address is under a TLD that can never deliver mail."""

    if not address:
        return False
    return address.strip().casefold().endswith(RESERVED_TLDS)


def is_live_paystack_key(secret: str | None) -> bool:
    """Paystack's live keys start sk_live_; test-mode keys start sk_test_."""

    return bool(secret) and not str(secret).startswith("sk_test_")


class NotSynthetic(Exception):
    """The seeder was pointed at a real account. It never writes one."""

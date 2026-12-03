"""Stand up a named /me scenario on demand (harness spec section 6).

    python scripts/seed_me_scenario.py --list
    python scripts/seed_me_scenario.py mastery-every-state
    python scripts/seed_me_scenario.py --all

Runs against DATABASE_URL. There is no staging, so this is meant to run
against production the way the safeguarding test did: every account it
writes is synthetic, on an @seed.nevo.example address that cannot receive
mail, kept out of reporting by construction, refused live payments and
refused a real guardian. It refuses to touch any account that is not
synthetic. Re-running a name replaces what it seeded before.

Prints the address and a fresh password for each, so the scenario can be
opened in the product (Yinka: rendering against a seeded account), and for
a guardian still to answer, the guardian link token.

On Heroku the image holds no scripts/, so pipe it in:
    heroku run --no-tty -a nevo-backend-eu -- python - --all < scripts/seed_me_scenario.py
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
from datetime import UTC, datetime

from nevo.auth.config import AuthSettings
from nevo.auth.security import HmacTokenService
from nevo.auth.wiring import build_credential_hasher
from nevo.core.config import get_settings
from nevo.db.session import create_engine, create_session_factory
from nevo.harness.seed import seed
from nevo.harness.states import SCENARIOS


async def main(names: list[str]) -> None:
    settings = AuthSettings()
    hasher = build_credential_hasher(settings)
    tokens = HmacTokenService(settings.auth_session_pepper.get_secret_value())
    engine = create_engine(get_settings().database_url)
    sessions = create_session_factory(engine)
    try:
        for name in names:
            scenario = SCENARIOS[name]
            password = secrets.token_urlsafe(12)
            seeded = await seed(
                sessions,
                scenario.state,
                hash_password=hasher.hash_password,
                protect_identifier=tokens.protect_identifier,
                now=scenario.clock(datetime.now(UTC)),
                password=password,
            )
            print(f"{name}\n  {scenario.claim}\n  {seeded.email}  {password}")
            if seeded.guardian_token:
                # Open <frontend>/guardian/<token> as the guardian, whether
                # they have answered, never did, or the fourteen days ran out.
                print(f"  guardian link token: {seeded.guardian_token}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="*", help="scenario names")
    parser.add_argument("--all", action="store_true", help="seed every scenario")
    parser.add_argument("--list", action="store_true", help="list the scenarios")
    args = parser.parse_args()
    if args.list or not (args.names or args.all):
        for name, scenario in SCENARIOS.items():
            print(f"{name:40} {scenario.claim}")
        raise SystemExit(0)
    unknown = [name for name in args.names if name not in SCENARIOS]
    if unknown:
        raise SystemExit(f"unknown scenario: {', '.join(unknown)}")
    asyncio.run(main(list(SCENARIOS) if args.all else args.names))

class E2eFixturesError(Exception):
    code = "e2e_fixtures_error"
    public_message = "E2E fixtures are not available."


class E2eFixturesNotAvailableError(E2eFixturesError):
    code = "e2e_fixtures_not_available"
    public_message = "E2E fixtures are not available"


class E2eFixturesSeedMissingError(E2eFixturesError):
    code = "e2e_fixtures_seed_missing"
    public_message = "Run the E2E fixture seed first"


class E2eFixturesNoClassError(E2eFixturesError):
    code = "e2e_fixtures_no_class"
    public_message = "The E2E learner has no class"

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.onboarding.repositories import SqlAlchemyOnboardingRepository
from nevo.onboarding.service import OnboardingService


def build_onboarding_service(session: AsyncSession) -> OnboardingService:
    """Build an ``OnboardingService`` over the router's own request session.

    Unlike ``nevo.permissions.wiring.build_permission_service`` and
    ``nevo.exports.wiring.build_iep_export_service``, this does not take an
    ``async_sessionmaker`` and is not built once at startup: it takes the
    same per-request ``AsyncSession`` the router's ``DatabaseSession``
    dependency already carries, and is built fresh inside each route. A
    single onboarding request reads and mutates the record several times
    before committing once at the end - as one router function used to - and
    a repository that opened its own session per call would turn that into
    several transactions, changing what a half-failed request leaves behind.
    """

    return OnboardingService(SqlAlchemyOnboardingRepository(session))

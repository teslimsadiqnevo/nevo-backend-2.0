from nevo.domain.school_registration.entities import SchoolRegistration
from nevo.school_registration.ports import SchoolRegistrationRepository


class SchoolRegistrationService:
    def __init__(self, *, repository: SchoolRegistrationRepository) -> None:
        self._repository = repository

    async def register(
        self, *, school_name: str, admin_name: str, email: str, password_hash: str
    ) -> SchoolRegistration:
        return await self._repository.register(
            school_name=school_name,
            admin_name=admin_name,
            email=email,
            password_hash=password_hash,
        )

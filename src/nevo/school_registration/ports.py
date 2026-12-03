from typing import Protocol

from nevo.domain.school_registration.entities import SchoolRegistration


class SchoolRegistrationRepository(Protocol):
    async def register(
        self, *, school_name: str, admin_name: str, email: str, password_hash: str
    ) -> SchoolRegistration: ...

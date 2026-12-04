from typing import Protocol
from uuid import UUID

from nevo.domain.pin_change.entities import ProvisionedStudent


class PinChangeRepository(Protocol):
    async def change_pin(
        self,
        *,
        user_id: UUID,
        current_pin: str | None,
        new_pin: str,
        ip_address: str,
    ) -> None: ...

    async def provision_student(
        self,
        *,
        onboarding_token: str,
        first_name: str,
        last_name: str | None,
        age: int | None,
        pin: str,
    ) -> ProvisionedStudent: ...

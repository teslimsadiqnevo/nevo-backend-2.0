from uuid import UUID

from nevo.domain.pin_change.entities import ProvisionedStudent
from nevo.pin_change.ports import PinChangeRepository


class PinChangeService:
    def __init__(self, *, repository: PinChangeRepository) -> None:
        self._repository = repository

    async def change_pin(
        self,
        *,
        user_id: UUID,
        current_pin: str | None,
        new_pin: str,
        ip_address: str,
    ) -> None:
        await self._repository.change_pin(
            user_id=user_id,
            current_pin=current_pin,
            new_pin=new_pin,
            ip_address=ip_address,
        )

    async def provision_student(
        self,
        *,
        onboarding_token: str,
        first_name: str,
        last_name: str | None,
        age: int | None,
        pin: str,
    ) -> ProvisionedStudent:
        return await self._repository.provision_student(
            onboarding_token=onboarding_token,
            first_name=first_name,
            last_name=last_name,
            age=age,
            pin=pin,
        )

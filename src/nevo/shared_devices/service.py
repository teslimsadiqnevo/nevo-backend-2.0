from uuid import UUID

from nevo.domain.shared_devices.entities import SharedDeviceProvisioning
from nevo.shared_devices.ports import SharedDeviceRepository


class SharedDeviceService:
    def __init__(self, *, repository: SharedDeviceRepository) -> None:
        self._repository = repository

    async def provision_profiles(
        self,
        *,
        device_id: UUID,
        school_id: UUID,
        student_ids: list[UUID],
        actor_id: UUID,
    ) -> SharedDeviceProvisioning:
        return await self._repository.provision(
            device_id=device_id,
            school_id=school_id,
            student_ids=student_ids,
            actor_id=actor_id,
        )

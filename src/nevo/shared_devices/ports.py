from typing import Protocol
from uuid import UUID

from nevo.domain.shared_devices.entities import SharedDeviceProvisioning


class SharedDeviceRepository(Protocol):
    async def provision(
        self,
        *,
        device_id: UUID,
        school_id: UUID,
        student_ids: list[UUID],
        actor_id: UUID,
    ) -> SharedDeviceProvisioning: ...

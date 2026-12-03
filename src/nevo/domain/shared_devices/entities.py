from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ProvisionedProfile:
    student_id: UUID
    first_name: str | None
    login_identifier: str
    avatar_shape: str
    avatar_colourway: str


@dataclass(frozen=True, slots=True)
class SharedDeviceProvisioning:
    device_id: UUID
    profiles: list[ProvisionedProfile]

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ProvisionedStudent:
    user_id: UUID
    login_identifier: str

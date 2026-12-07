from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class AdminSupportRequestResult:
    status: str
    notified_admin_count: int

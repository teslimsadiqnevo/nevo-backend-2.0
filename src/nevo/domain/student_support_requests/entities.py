from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AdminSupportRequestResult:
    status: str
    notified_admin_count: int

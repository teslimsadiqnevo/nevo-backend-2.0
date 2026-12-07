from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SchoolRegistration:
    school_id: UUID
    admin_id: UUID
    school_code: str
    admin_email: str
    admin_first_name: str | None
    confirmation_token: str

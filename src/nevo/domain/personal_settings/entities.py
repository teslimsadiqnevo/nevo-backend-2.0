from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class PersonalSettingsSnapshot:
    user_id: UUID
    preferences: dict[str, object]
    avatar_tone: str | None

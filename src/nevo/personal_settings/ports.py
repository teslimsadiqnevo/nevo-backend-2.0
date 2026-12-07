from typing import Protocol
from uuid import UUID

from nevo.domain.personal_settings.entities import PersonalSettingsSnapshot


class PersonalSettingsRepository(Protocol):
    async def snapshot(self, user_id: UUID) -> PersonalSettingsSnapshot: ...

    async def save(
        self, user_id: UUID, *, preferences: dict[str, object], avatar_tone: str | None
    ) -> PersonalSettingsSnapshot: ...

from uuid import UUID

from nevo.domain.learner_profiles.vocabulary import contains_learning_style
from nevo.domain.personal_settings.entities import PersonalSettingsSnapshot
from nevo.personal_settings.errors import LearningStyleNotStoredError
from nevo.personal_settings.ports import PersonalSettingsRepository


def merge_preferences(
    stored: dict[str, object],
    incoming: dict[str, object],
) -> dict[str, object]:
    """One rule for both settings paths. Null removes a key."""
    if contains_learning_style(incoming):
        raise LearningStyleNotStoredError()
    merged = {**dict(stored), **incoming}
    return {key: value for key, value in merged.items() if value is not None}


class PersonalSettingsService:
    def __init__(self, *, repository: PersonalSettingsRepository) -> None:
        self._repository = repository

    async def settings_for(self, user_id: UUID) -> PersonalSettingsSnapshot:
        return await self._repository.snapshot(user_id)

    async def update_settings(
        self, user_id: UUID, incoming_preferences: dict[str, object]
    ) -> PersonalSettingsSnapshot:
        current = await self._repository.snapshot(user_id)
        avatar_tone = current.avatar_tone
        if "avatarTone" in incoming_preferences:
            avatar_tone = str(incoming_preferences["avatarTone"] or "").strip()[:40] or None
        merged = merge_preferences(current.preferences, incoming_preferences)
        return await self._repository.save(
            user_id, preferences=merged, avatar_tone=avatar_tone
        )

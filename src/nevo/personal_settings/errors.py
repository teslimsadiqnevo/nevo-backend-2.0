class PersonalSettingsError(Exception):
    """Base error for personal settings."""


class LearningStyleNotStoredError(PersonalSettingsError):
    """Learning-format preferences are not stored on an account."""

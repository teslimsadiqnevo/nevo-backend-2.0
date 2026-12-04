from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NotificationPreferenceRecord:
    category: str
    in_app: bool
    email: bool


@dataclass(frozen=True, slots=True)
class NotificationPreferenceUpdate:
    saved: list[str]
    rejected: list[dict[str, str]]

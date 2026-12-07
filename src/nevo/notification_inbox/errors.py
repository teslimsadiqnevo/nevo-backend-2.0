class NotificationInboxError(Exception):
    """Base error for the notification inbox."""


class NotificationNotFoundError(NotificationInboxError):
    """The notification does not exist, or belongs to someone else."""

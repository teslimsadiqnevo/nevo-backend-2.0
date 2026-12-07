class SharedDeviceError(Exception):
    """Base error for the shared-device provisioning flow."""


class StudentsNotFoundError(SharedDeviceError):
    """One or more requested student ids are not active students at this school."""


class MissingLoginIdentifierError(SharedDeviceError):
    """A requested student has no login identifier to show on the tile."""


class ForeignDeviceError(SharedDeviceError):
    """The device id is already provisioned for a different school."""

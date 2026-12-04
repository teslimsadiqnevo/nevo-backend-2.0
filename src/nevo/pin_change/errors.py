class PinChangeError(Exception):
    """Base error for PIN set/create."""


class CurrentPinRequiredError(PinChangeError):
    """The caller's current PIN did not match, or was not supplied."""


class OnboardingTokenInvalidError(PinChangeError):
    """The onboarding token is missing, used, or expired."""

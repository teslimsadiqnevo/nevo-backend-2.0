class SchoolRegistrationError(Exception):
    """Base error for school registration."""


class EmailAlreadyRegisteredError(SchoolRegistrationError):
    """Raised when the email already belongs to an account."""

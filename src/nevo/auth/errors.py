from datetime import datetime


class AuthError(Exception):
    code = "authentication_failed"
    public_message = "Unable to authenticate with the supplied credentials."


class InvalidCredentialsError(AuthError):
    pass


class RateLimitExceededError(AuthError):
    code = "too_many_attempts"
    public_message = "Too many attempts. Please wait before trying again."

    def __init__(self, retry_at: datetime) -> None:
        super().__init__(self.public_message)
        self.retry_at = retry_at


class InvalidSessionError(AuthError):
    code = "invalid_session"
    public_message = "Your session is no longer valid. Please sign in again."


class SessionExpiredError(InvalidSessionError):
    code = "session_expired"
    public_message = "Your session has expired. Please sign in again."


class SessionRevokedError(InvalidSessionError):
    code = "session_revoked"
    public_message = "You were signed out. Sign in again to continue."


class AccountClosedError(InvalidSessionError):
    """The account is gone, not resting.

    A removed child told their account is "on pause" is being told their
    school can turn it back on, which is not true and leaves them opening the
    app again. Its own code so the screen can say the right thing. Ask B58,
    design D53.
    """

    code = "account_closed"
    public_message = "This account has been closed. Your school can tell you more."


class EmailUnverifiedError(AuthError):
    """An individual (/me) account with the right password and no proven address.

    Only ever raised after the password matched, so it tells nobody anything
    they did not already know - and it beats telling a person who closed the
    tab before entering their code that their password is wrong.
    """

    code = "email_unverified"
    public_message = "Confirm your email address with the code we sent before signing in."


class AccountPausedError(InvalidSessionError):
    code = "account_paused"
    public_message = "This account is on pause. Your school can turn it back on."


class SessionReplacedError(InvalidSessionError):
    code = "session_replaced"
    public_message = "You logged in on another device, your progress has been saved."


class CurrentPasswordIncorrectError(AuthError):
    code = "current_password_incorrect"
    public_message = "The current password did not match."


class ResetLinkInvalidError(AuthError):
    code = "reset_link_invalid"
    public_message = "Reset link is invalid or expired"


class SchoolCodeRequiredError(AuthError):
    code = "school_code_required"
    public_message = (
        "That email or phone number is registered at more than one school. "
        "Enter your school code to continue."
    )

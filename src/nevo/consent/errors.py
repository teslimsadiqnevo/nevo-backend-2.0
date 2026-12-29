class ConsentError(Exception):
    code = "consent_error"
    public_message = "The consent request could not be completed."


class MissingSchoolContextError(ConsentError):
    code = "missing_school_context"
    public_message = "A school context is required."


class StudentNotFoundError(ConsentError):
    code = "student_not_found"
    public_message = "The student was not found in this school."


class InvalidParentContactError(ConsentError):
    code = "invalid_parent_contact"
    public_message = "Enter a valid parent email address or phone number."


class InvalidConsentMethodError(ConsentError):
    code = "invalid_consent_method"
    public_message = "That confirmation method is not valid for this path."


class InvalidConsentInvitationError(ConsentError):
    code = "invalid_consent_invitation"
    public_message = "This consent link is invalid, expired, or already used."


class ParentAccountConflictError(ConsentError):
    code = "parent_account_conflict"
    public_message = "That contact belongs to an incompatible account."


class StudentConsentAccessError(ConsentError):
    code = "student_consent_access_denied"
    public_message = "Only a student can check this consent gate."


class ConsentRequiredError(ConsentError):
    code = "consent_required"
    public_message = "Parent or school consent is required to continue."


class ConsentPendingError(ConsentRequiredError):
    code = "consent_pending"
    public_message = "Consent is awaiting confirmation."


class ConsentUnavailableError(ConsentError):
    code = "consent_service_unavailable"
    public_message = "Consent could not be checked. Please try again later."


class ConsentWithdrawnError(ConsentError):
    code = "consent_withdrawn"
    public_message = "A parent or guardian has withdrawn consent for this learner."


class ParentLinkNotFoundError(ConsentError):
    code = "parent_link_not_found"
    public_message = "That parent or guardian is not linked to this learner."


class ConsentAlreadyGivenError(ConsentError):
    """Asking again for a consent this child already has (S61)."""

    code = "consent_already_given"
    public_message = (
        "This consent has already been given for this learner, so there is nothing to send."
    )


class PermissionIsWholeError(ConsentError):
    """An answer to some of the one permission and not the rest (L241)."""

    code = "permission_is_whole"
    public_message = (
        "Using Nevo and having the work handled outside Nigeria are one "
        "permission. Agree to both, or to neither."
    )


class ParentAlreadyRefusedError(ConsentError):
    """This parent was asked about this child and did not consent.

    The agreement's wording is that we keep a minimal record of the refusal
    so we do not contact them again. Enforced where the contact would happen,
    because a rule against contacting somebody is worth nothing if it lives
    only in a screen.
    """

    code = "parent_already_refused"
    public_message = (
        "This parent was already asked about this learner and did not consent. "
        "Nevo does not contact them again. Speak to them directly if something "
        "has changed."
    )


class GuardianAlreadyLinkedError(ConsentError):
    """That email is already one of this learner's guardians (T18)."""

    code = "guardian_already_linked"
    public_message = "That email already belongs to one of this learner's guardians."


class ConsentBelongsToAnotherGuardianError(ConsentError):
    """Only the guardian who gave a consent may withdraw it (S89, SCRUM-306).

    The same rule, and the same words, as the signed-in route in
    nevo.api.parent_rights, so a link can no longer do what an account can't.
    """

    code = "consent_belongs_to_another_guardian"
    public_message = (
        "Another of this child's grown-ups gave this permission, so "
        "only they can take it back. Speak to them, or to the school."
    )


def may_withdraw(confirmed_by_parent_id: object, parent_id: object) -> bool:
    """Whether this guardian may withdraw a consent.

    Where no parent gave it (the school recorded it, or confirmed it itself),
    any linked guardian may, or it could never be withdrawn by anybody.
    """

    return confirmed_by_parent_id is None or confirmed_by_parent_id == parent_id

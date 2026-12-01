class PermissionError(Exception):
    code = "permission_error"
    public_message = "The requested permission operation could not be completed."


class PermissionDeniedError(PermissionError):
    code = "permission_denied"
    public_message = "You do not have permission to perform this action."


class TeamMemberNotFoundError(PermissionError):
    code = "team_member_not_found"
    public_message = "The requested team member was not found."


class TeamMemberAlreadyExistsError(PermissionError):
    code = "team_member_exists"
    public_message = "A user with this email already belongs to the platform."


class InvalidInvitationError(PermissionError):
    code = "invalid_invitation"
    public_message = "This invitation is invalid or has expired."


class LastOversightAdminError(PermissionError):
    code = "last_oversight_admin"
    public_message = "A school must retain at least one oversight administrator."


class LastSeniorAdminError(PermissionError):
    code = "last_senior_admin"
    public_message = (
        "Make another active administrator senior before removing the final senior role."
    )


class LastLearningSupportHolderError(PermissionError):
    code = "last_learning_support_holder"
    public_message = "Grant Learning Support to another person before changing the final holder."


class LastAdminLearningSupportHolderError(LastLearningSupportHolderError):
    """L86: at least one administrator holds Learning Support. S41."""

    code = "last_admin_learning_support_holder"
    public_message = (
        "At least one administrator must hold Learning Support. Grant it to "
        "another administrator first."
    )


class LearningSupportGrantActiveError(PermissionError):
    code = "learning_support_grant_active"
    public_message = "Remove this person's Learning Support grant before removing the SENCo scope."


class SelfScopeRemovalError(PermissionError):
    code = "cannot_remove_own_oversight"
    public_message = "You cannot remove your own oversight permission."


class SelfDeactivationError(PermissionError):
    code = "cannot_deactivate_self"
    public_message = "You cannot deactivate your own administrator account."


class SsoManagedTeamError(PermissionError):
    code = "sso_managed_team"
    public_message = "This school's team is managed through its SSO provider."


class InvalidAdminRoleError(PermissionError):
    code = "invalid_admin_role"
    public_message = "Student accounts cannot be added to the admin team."


class AdminSeatLimitReachedError(PermissionError):
    code = "admin_seat_limit_reached"
    public_message = (
        "This school has used all of its admin seats. Contact your relationship "
        "manager if the school needs a higher allowance."
    )

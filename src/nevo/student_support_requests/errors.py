class StudentSupportRequestError(Exception):
    code = "student_support_request_error"
    public_message = "The support request could not be completed."


class DeactivatedStudentNotFoundError(StudentSupportRequestError):
    code = "deactivated_student_not_found"
    public_message = "Deactivated student not found"


class NoAdminAvailableError(StudentSupportRequestError):
    code = "no_admin_available"
    public_message = "No active school administrator is available"

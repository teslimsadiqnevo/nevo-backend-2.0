class AssignmentError(Exception):
    code = "assignment_error"
    public_message = "The assignment could not be completed."


class AssignmentNotFoundError(AssignmentError):
    code = "assignment_not_found"
    public_message = "Assignment was not found."


class NoAssignableStudentsError(AssignmentError):
    code = "no_assignable_students"
    public_message = "At least one student is required."

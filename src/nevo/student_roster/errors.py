class StudentRosterError(Exception):
    code = "student_roster_error"
    public_message = "The requested student operation could not be completed."


class StudentNotFoundError(StudentRosterError):
    code = "student_not_found"
    public_message = "Student not found"


class AdmissionNumberInUseError(StudentRosterError):
    code = "admission_number_in_use"

    def __init__(self, admission_number: str) -> None:
        self.admission_number = admission_number
        self.public_message = (
            f"{admission_number} already belongs to a learner at this school. "
            "Two children cannot share one, because it is how each of them signs in."
        )
        super().__init__(self.public_message)


class StudentEmailAlreadyInUseError(StudentRosterError):
    code = "email_already_in_use"
    public_message = "That email address already belongs to a Nevo account."


class RetentionPurgedError(StudentRosterError):
    code = "learner_retention_purged"
    public_message = "This learner's records have been erased and cannot be restored."


class ConsentWithdrawnError(StudentRosterError):
    code = "consent_withdrawn"
    public_message = "Processing consent must be renewed before restoring access."

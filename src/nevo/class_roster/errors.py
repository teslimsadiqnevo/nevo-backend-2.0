from uuid import UUID


class ClassRosterError(Exception):
    code = "class_roster_error"
    public_message = "The requested class operation could not be completed."


class ClassNotFoundError(ClassRosterError):
    code = "class_not_found"
    public_message = "Class not found"


class DuplicateClassError(ClassRosterError):
    code = "class_already_exists"

    def __init__(
        self,
        *,
        existing_id: UUID,
        existing_name: str,
        existing_academic_session: str,
        attempted_name: str,
    ) -> None:
        self.existing_id = existing_id
        self.existing_name = existing_name
        self.existing_academic_session = existing_academic_session
        self.attempted_name = attempted_name
        self.public_message = (
            f"{existing_name} already exists for {existing_academic_session}."
            " Rename this one, or open the existing class."
        )
        super().__init__(self.public_message)

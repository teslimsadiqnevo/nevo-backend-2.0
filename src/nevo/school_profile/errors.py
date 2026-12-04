class SchoolProfileError(Exception):
    code = "school_profile_error"
    public_message = "The requested school profile operation could not be completed."


class SchoolNotFoundError(SchoolProfileError):
    code = "school_not_found"
    public_message = "School not found"

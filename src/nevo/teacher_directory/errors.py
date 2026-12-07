class TeacherDirectoryError(Exception):
    code = "teacher_directory_error"
    public_message = "The requested teacher directory operation could not be completed."


class TeacherNotFoundError(TeacherDirectoryError):
    code = "teacher_not_found"
    public_message = "Teacher not found"

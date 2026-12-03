class ConceptNotFound(Exception):
    """The concept id does not exist, or is not this student's school's."""


class OutsideWorkEventConflict(Exception):
    """The client event id was already used for a different report."""

class ActiveSessionNotFound(Exception):
    """The learner has no active lesson sitting matching this session id."""


class LessonSectionNotFound(Exception):
    """The segment id does not belong to the sitting's lesson."""

"""FastAPI wiring for the lesson review router.

The service layer takes the request's own ``AsyncSession`` directly - the
same session FastAPI already hands every route through ``DatabaseSession``
- rather than owning a sessionmaker the way the long-lived, app-startup
services in ``nevo.intelligence.wiring`` do. There is no service object to
construct here; the one thing worth wiring as a reusable FastAPI dependency
is the lesson+actor lookup almost every route starts with.
"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends

from nevo.api.auth import PrincipalDependency
from nevo.api.dependencies import DatabaseSession
from nevo.db.models.account import User
from nevo.db.models.content import Lesson
from nevo.lesson_review import service


async def _lesson_for_review_dependency(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
) -> tuple[Lesson, User]:
    return await service.lesson_for_review(session, principal, lesson_id)


#: ``(lesson, actor)`` for the ``{lesson_id}`` a route is handling, with the
#: school-membership and role check already done.
LessonForReview = Annotated[tuple[Lesson, User], Depends(_lesson_for_review_dependency)]

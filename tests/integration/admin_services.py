"""Wire the services the product_admin router reads off app.state.

Production wires them in nevo.main at startup. A test that builds a bare app
with only the router has to do the same, or every route answers 503.
"""

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nevo.class_roster.wiring import build_class_roster_service
from nevo.feedback.wiring import build_feedback_service
from nevo.notification_inbox.wiring import build_notification_inbox_service
from nevo.personal_settings.wiring import build_personal_settings_service
from nevo.school_profile.wiring import build_school_profile_service
from nevo.student_roster.wiring import build_student_roster_service
from nevo.teacher_directory.wiring import build_teacher_directory_service


def wire_admin_services(app: FastAPI, sessions: async_sessionmaker[AsyncSession]) -> None:
    app.state.personal_settings_service = build_personal_settings_service(sessions)
    app.state.feedback_service = build_feedback_service(sessions)
    app.state.school_profile_service = build_school_profile_service(sessions)
    app.state.teacher_directory_service = build_teacher_directory_service(sessions)
    app.state.notification_inbox_service = build_notification_inbox_service(sessions)
    app.state.class_roster_service = build_class_roster_service(sessions)
    app.state.student_roster_service = build_student_roster_service(sessions)

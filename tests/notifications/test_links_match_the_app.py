"""Every page the backend links to is a page the app has.

The routes are Yinka's list of 8 Dec, checked against the app live on 18 Dec.
Five links pointed at pages that never existed, among them the one in an
invited administrator's email, and nothing failed. When the app adds a page
the backend links to, add it here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from nevo.domain.accounts.vocabulary import STUDENT_NOTIFICATION_SHAPES
from nevo.notifications import links

SRC = Path(__file__).resolve().parents[2] / "src" / "nevo"

#: "*" stands for one id or token.
APP_ROUTES = """
/me /me/signup /me/verify /me/sign-in /me/forgot-password /me/onboarding /me/home
/me/warm-up /me/lessons /me/upload /me/lessons/* /me/lessons/*/review
/me/lessons/*/summary /me/lessons/*/review-session /me/progress /me/profile
/me/profile/password /me/plan /me/tiers /me/checkout /me/billing/complete
/me/enquiry /me/waiting /guardian/* /join/*
/auth/login /auth/sign-in /auth/forgot-pin /student/onboarding
/student/onboarding/school /student/onboarding/teacher-join
/student/onboarding/sequence /student/onboarding/continue /student/dashboard
/student/lessons /student/lessons/* /student/lessons/*/review
/student/lessons/*/summary /student/lessons/*/review-session /student/progress
/student/progress/* /student/downloads /student/connect /student/warm-up
/student/profile /student/profile/pin /student/profile/feedback /student/waiting
/student/unavailable /student/unchecked
/auth/teacher /auth/teacher/activate /teacher/onboarding/welcome
/teacher/dashboard /teacher/classes /teacher/classes/* /teacher/students/*
/teacher/students/*/recommend /teacher/students/*/clear-pin /teacher/lessons
/teacher/lessons/upload /teacher/lessons/upload/bulk /teacher/lessons/*
/teacher/lessons/*/review /teacher/lessons/*/structure /teacher/lessons/*/variants
/teacher/lessons/*/media /teacher/lessons/assign /teacher/insights
/teacher/connect /teacher/learning-support /teacher/profile /teacher/help
/admin /admin/onboarding /auth/admin /auth/admin/activate /auth/admin/confirm/*
/admin/dashboard /admin/roster /admin/activate /admin/students /admin/students/*
/admin/students/*/consent /admin/students/date-of-birth /admin/classes
/admin/classes/* /admin/teachers /admin/teachers/* /admin/invitations /admin/team
/admin/senco /admin/senco/* /admin/senco/export /admin/safeguarding
/admin/reports /admin/reports/transformation /admin/reports/year-groups
/admin/adaptations /admin/compliance /admin/billing /admin/billing/home
/admin/billing/invoices/* /admin/sso /admin/sso/home /admin/notifications
/admin/settings
/parent-sign-in /parent-portal /parent-portal/data /parent-portal/changes
/parent-portal/date-check /parent-portal/settings /parent/* /parent/withdraw/*
/parent /reset-password /auth/forgot-password /legal/providers
""".split()


def _is_a_page(path: str) -> bool:
    path = path.split("?")[0]
    # /parent/* takes a token, so a fixed word there is a wrong address, not
    # a page: exactly how /parent/notifications looked fine and was not.
    if path in APP_ROUTES:
        return True
    return any(
        "*" in route and re.fullmatch(re.escape(route).replace(r"\*", r"\{\}"), path)
        for route in APP_ROUTES
    )


def _literals(node: ast.expr) -> list[str]:
    """The strings an expression can be, with each f-string field as {}."""

    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.JoinedStr):
        return [
            "".join(
                str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values
            )
        ]
    if isinstance(node, ast.IfExp):
        return _literals(node.body) + _literals(node.orelse)
    return []


def test_every_notice_opens_a_page_the_app_has() -> None:
    found: list[tuple[str, str]] = []
    for file in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.keyword) and node.arg == "navigates_to":
                found += [(file.name, path) for path in _literals(node.value)]
    assert len(found) > 10
    assert [(name, path) for name, path in found if not _is_a_page(path)] == []


def test_every_child_notice_opens_a_page_the_app_has() -> None:
    paths = [shape.navigates_to for shape in STUDENT_NOTIFICATION_SHAPES.values()]
    assert [path for path in paths if not _is_a_page(path)] == []


def test_every_emailed_link_opens_a_page_the_app_has() -> None:
    paths = {
        value
        for name, value in vars(links).items()
        if name.endswith("_PATH") and isinstance(value, str)
    }
    assert [
        path for path in paths if path not in APP_ROUTES and f"{path}/*" not in APP_ROUTES
    ] == []

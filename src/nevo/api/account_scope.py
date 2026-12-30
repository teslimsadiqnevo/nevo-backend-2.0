"""The route guard: which kind of account may reach which route.

/me, Phase 0, ruling B (Lydia, 24 November 2026).

There are some two hundred places in this backend that resolve something by
matching on a school. For an account with no school every one of them returns
nothing rather than failing: ``school_id = NULL`` is neither true nor false in
SQL, so it matches no rows and the query succeeds. The learner sees an empty
page, the log shows a normal request, and nobody finds out. Triaging each
query is the version where three are missed, so the guard goes here, at the
route, once.

The rule fails closed:

* Every authenticated route is **school-only** unless it is listed below.
  An individual (/me) account reaching one is refused here, loudly, before the
  handler or any query runs.
* Every route under ``/api/v1/me`` is **individual-only**. A school account
  reaching one is refused the same way.
* A route that must work for both kinds is opened explicitly in
  ``SHARED_ROUTES``, and only after its school lookups have been read and made
  to work without a school. Adding a route there is the act of declaring it
  swept; do not add one to make a test pass.

A school account whose learner has no school (a broken roster row) is refused
on a school-only route too, rather than being handed the empty answers the
NULL comparison would give it.
"""

from __future__ import annotations

from enum import StrEnum

from fastapi import HTTPException, Request, status

from nevo.domain.auth.entities import AuthPrincipal

API_PREFIX = "/api/v1"
INDIVIDUAL_PREFIX = f"{API_PREFIX}/me"


class AccountType(StrEnum):
    SCHOOL = "school"
    INDIVIDUAL = "individual"


class RouteAudience(StrEnum):
    SCHOOL_ONLY = "school_only"
    INDIVIDUAL_ONLY = "individual_only"
    SHARED = "shared"


#: Routes both kinds of account may reach, as (METHOD, path template).
#:
#: Session housekeeping only, for now: an individual account has to be able
#: to read its own session, keep it alive and end it. The 38 learner-surface
#: lookups (dashboard, lessons, onboarding, uploads, mastery) join this list
#: one by one as Phases 2, 3 and 5 make them work without a school.
SHARED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", f"{API_PREFIX}/auth/session"),
        ("GET", f"{API_PREFIX}/auth/me"),
        # S200: what this account accepted. A learner's rows are their own.
        ("GET", f"{API_PREFIX}/agreements/me"),
        ("POST", f"{API_PREFIX}/auth/session/refresh"),
        ("POST", f"{API_PREFIX}/auth/logout"),
        # A crash report reads nothing at all, by school or otherwise, so a
        # /me crash is kept rather than refused (ME-K20).
        ("POST", f"{API_PREFIX}/client-errors"),
        # ME-K1 (Teslim, 9 Dec): swept, no school lookups. Change of password
        # and the learner's own preferences; the other engine routes keep the
        # /me stand-ins (deliveryState at session start, nextWork).
        ("POST", f"{API_PREFIX}/auth/password/change"),
        ("GET", f"{API_PREFIX}/settings/me"),
        ("PUT", f"{API_PREFIX}/settings/me"),
        # Phase 2: the learner's home, lesson list and onboarding, each read
        # and made to work with no school (nevo.intelligence.learner_scope).
        ("GET", f"{API_PREFIX}/students/me/dashboard"),
        ("GET", f"{API_PREFIX}/lessons"),
        ("GET", f"{API_PREFIX}/students/me/onboarding"),
        # Answered from the learner's own consent (adult: not required;
        # under eighteen: their guardian's), never the school record.
        ("GET", f"{API_PREFIX}/students/me/consent-gate"),
        # The onboarding assessment's results, which set the baseline band.
        ("POST", "/api/baseline/trials"),
        ("POST", "/api/baseline/submit"),
        # Phase 3: a learner uploads their own material, gated once on
        # consent and monthly allowance (nevo.me.usage).
        ("POST", f"{API_PREFIX}/uploads"),
        ("POST", f"{API_PREFIX}/uploads/text"),
        ("POST", f"{API_PREFIX}/uploads/photo"),
        ("GET", f"{API_PREFIX}/uploads"),
        ("GET", f"{API_PREFIX}/uploads/{{upload_id}}"),
        ("POST", f"{API_PREFIX}/uploads/{{upload_id}}/confirm"),
        ("POST", f"{API_PREFIX}/uploads/{{upload_id}}/cancel"),
        # Phase 5: a learner may read their own mastery and nobody else's
        # (can_access_student); class and school views stay school-only.
        ("GET", "/api/mastery/student/{student_id}"),
        # The lesson player, for a learner's own lessons (owns_lesson in
        # _lesson_for_actor). Offline packages stay closed: they are a
        # top-tier feature not built for /me yet.
        ("GET", f"{API_PREFIX}/lessons/{{lesson_id}}"),
        ("POST", f"{API_PREFIX}/lessons/{{lesson_id}}/session"),
        ("POST", f"{API_PREFIX}/lessons/{{lesson_id}}/attempts"),
        ("GET", f"{API_PREFIX}/lessons/{{lesson_id}}/attempts"),
        ("GET", f"{API_PREFIX}/lessons/{{lesson_id}}/sessions/{{session_id}}/comprehension"),
        ("POST", f"{API_PREFIX}/lessons/{{lesson_id}}/sessions/{{session_id}}/break"),
        (
            "PUT",
            f"{API_PREFIX}/lessons/{{lesson_id}}/sessions/{{session_id}}"
            "/segments/{segment_id}/preferences",
        ),
        ("PUT", f"{API_PREFIX}/lessons/{{lesson_id}}/progress"),
        # Away/return, the player's focus events: without them no answer has a
        # trustworthy time, and per-level mastery cannot build for a /me
        # learner at all. The handler resolves only the learner's own sitting
        # and a segment of its lesson; nothing in it matches on a school.
        ("POST", f"{API_PREFIX}/students/me/sessions/{{session_id}}/attention"),
        ("POST", "/api/content/media/url"),
        # ME-K38 (Lydia's M50, 16 Dec): the engine's six routes, each read
        # and swept for a learner with no school.
        # 1. Adjusting a lesson under way; prepare_adaptation takes a /me
        #    learner's own lesson (owns_lesson) where a school's needs an
        #    assignment.
        ("POST", "/api/intelligence/adapt"),
        # 2. Concepts due for review: the learner's own schedule
        #    (can_access_student lets an account reach only itself).
        ("GET", "/api/scheduler/due-reviews/{student_id}"),
        ("POST", "/api/scheduler/record-review"),
        # 3. The recalibration prompt. With no school's probe bank it serves
        #    the device task, which needs none.
        ("GET", "/api/baseline/recalibrate-prompt/{student_id}"),
        ("POST", "/api/baseline/recalibrate-prompt/{student_id}/response"),
        # 4. Guided questions: ME-K24's guided steps, served by adapt and
        #    answered here against the learner's own sitting.
        ("POST", "/api/intelligence/guided-questions/answer"),
        # 5. Answers typed on paper, against the learner's own sitting; a /me
        #    lesson's checks stand approved by its own learner.
        ("POST", f"{API_PREFIX}/students/me/lessons/{{lesson_id}}/paper-work/typed"),
        ("GET", f"{API_PREFIX}/students/me/lessons/{{lesson_id}}/paper-work"),
        # Practice, on their own lesson (_lesson_for_actor).
        ("GET", f"{API_PREFIX}/students/me/lessons/{{lesson_id}}/practice"),
        ("POST", f"{API_PREFIX}/students/me/lessons/{{lesson_id}}/practice/{{item_id}}/answer"),
        # 6. The notification bell and its switches: every one of these reads
        #    by recipient, never by school.
        ("GET", "/api/notifications"),
        ("GET", "/api/notifications/unread-count"),
        ("POST", "/api/notifications/{notification_id}/read"),
        ("GET", f"{API_PREFIX}/notifications/unread-exists"),
        ("POST", f"{API_PREFIX}/notifications/read-all"),
        ("POST", f"{API_PREFIX}/notifications/{{notification_id}}/archive"),
        ("POST", f"{API_PREFIX}/notifications/{{notification_id}}/restore"),
        ("GET", f"{API_PREFIX}/notification-preferences"),
        ("PUT", f"{API_PREFIX}/notification-preferences"),
        # The four a /me lesson still leaned on after ME-K38.
        # 1. A lesson's accommodations: worked out from the learner's own
        #    sittings, and consent read from their own (never a school's).
        ("GET", "/api/session/state/{student_id}"),
        ("GET", "/api/intelligence/accommodations/{student_id}"),
        # 2. Ideas due for review, by name: their own lessons' concepts
        #    (learner_concepts).
        ("GET", f"{API_PREFIX}/students/me/due-concepts"),
        # 3. The step-up, on their own lesson and sitting.
        ("POST", f"{API_PREFIX}/lessons/{{lesson_id}}/sessions/{{session_id}}/step-up"),
        # 4. A lesson's signals: a batch naming a lesson must name their own.
        ("POST", "/api/signals/"),
    }
)


def is_individual_path(path: str) -> bool:
    return path == INDIVIDUAL_PREFIX or path.startswith(f"{INDIVIDUAL_PREFIX}/")


def audience_for(method: str, path: str) -> RouteAudience:
    """Classify a route by its path template (not the concrete URL)."""

    if (method.upper(), path) in SHARED_ROUTES:
        return RouteAudience.SHARED
    if is_individual_path(path):
        return RouteAudience.INDIVIDUAL_ONLY
    return RouteAudience.SCHOOL_ONLY


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    # The template, so /api/v1/students/{id} classifies the same for every id.
    # Fall back to the URL only if the router did not record a route.
    return path if isinstance(path, str) else request.url.path


def _refuse(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": code, "message": message},
    )


def enforce_account_scope(request: Request, principal: AuthPrincipal) -> None:
    """Refuse a principal whose account kind this route does not serve."""

    audience = audience_for(request.method, _route_path(request))
    if audience is RouteAudience.SHARED:
        return

    individual = principal.account_type == AccountType.INDIVIDUAL
    if audience is RouteAudience.INDIVIDUAL_ONLY:
        if not individual:
            raise _refuse(
                "individual_account_required",
                "This route serves individual accounts only.",
            )
        return

    # School-only from here.
    if individual:
        raise _refuse(
            "school_account_required",
            "This route serves school accounts only.",
        )
    if principal.role == "student" and principal.school_id is None:
        # A school learner with no school would get an empty answer from every
        # lookup on this route. Say so instead.
        raise _refuse(
            "school_scope_missing",
            "This account is not linked to a school.",
        )

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from nevo.api.casing import CAMEL_CONFIG
from nevo.api.permissions import RequireScope
from nevo.api.response_models import CamelResponse
from nevo.domain.accounts.vocabulary import (
    RosterSyncStatus,
    SsoConnectionStatus,
    SsoFirstUseDestination,
    SsoProvider,
    UserRole,
)
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.domain.sso.entities import (
    RosterSyncHistory,
    RosterSyncResult,
    RosterSyncRunView,
    SsoConnectionHealth,
    SsoDisconnection,
    SsoLoginResult,
    SsoReauthorisation,
    SsoStart,
)
from nevo.ops.support_alerts import Throttle, support_alert
from nevo.sso.service import (
    DEFAULT_SYNC_HISTORY_WINDOW_DAYS,
    MAX_SYNC_HISTORY_WINDOW_DAYS,
    SsoDisconnectedError,
    SsoService,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["sso"])


class SsoStartResponse(BaseModel):
    model_config = CAMEL_CONFIG

    authorization_url: str
    school_entry_url: str

    @classmethod
    def from_start(cls, start: SsoStart) -> "SsoStartResponse":
        return cls(
            authorization_url=start.authorization_url,
            school_entry_url=start.school_entry_url,
        )


class SsoStartRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    school_slug: str = Field(alias="schoolSlug", min_length=1, max_length=100)
    provider: SsoProvider


class SsoCallbackResponse(BaseModel):
    model_config = CAMEL_CONFIG

    access_token: str
    token_type: Literal["bearer"]
    expires_at: str
    user_id: str
    role: UserRole
    replaced_session: bool
    destination: SsoFirstUseDestination

    @classmethod
    def from_result(cls, result: SsoLoginResult) -> "SsoCallbackResponse":
        return cls(
            access_token=result.session.access_token,
            token_type=result.session.token_type,
            expires_at=result.session.expires_at.isoformat(),
            user_id=str(result.session.user_id),
            role=result.session.role,
            replaced_session=result.session.replaced_session,
            destination=result.destination,
        )


class SsoRosterSyncResponse(CamelResponse):
    status: RosterSyncStatus
    imported_students: int
    imported_teachers: int
    missing_teacher_class_mappings: int
    issue_ids: list[str]

    @classmethod
    def from_result(cls, result: RosterSyncResult) -> "SsoRosterSyncResponse":
        return cls(
            status=result.status,
            imported_students=result.imported_students,
            imported_teachers=result.imported_teachers,
            missing_teacher_class_mappings=result.missing_teacher_class_mappings,
            issue_ids=[str(item) for item in result.issue_ids],
        )


class RosterSyncAcceptedResponse(BaseModel):
    """What starting a roster sync hands back, and how to watch it finish.

    A sync pages through every class and every member of every class through
    the provider's API. For a real school that is minutes, so it is not
    something to hold a request open for.
    """

    model_config = ConfigDict(populate_by_name=True)

    run_id: UUID = Field(alias="runId")
    status: RosterSyncStatus
    poll_url: str = Field(alias="pollUrl")

    @classmethod
    def started(cls, run_id: UUID) -> "RosterSyncAcceptedResponse":
        return cls(
            runId=run_id,
            status=RosterSyncStatus.RUNNING,
            pollUrl=f"/api/v1/admin/sso/roster-sync/{run_id}",
        )


class SsoDataFlowCategoryResponse(BaseModel):
    key: str
    description: str
    purpose: str


#: How much warning a school gets. Long enough to raise a ticket with their
#: own IT department and have it done, which is the constraint that matters:
#: renewing a client secret is their job, not ours.
CREDENTIAL_WARNING = timedelta(days=45)


def _days_until(moment: datetime | None) -> int | None:
    if moment is None:
        return None
    return (moment - datetime.now(UTC)).days


def _expiring_soon(moment: datetime | None) -> bool:
    if moment is None:
        return False
    return moment - datetime.now(UTC) <= CREDENTIAL_WARNING


class SsoConnectionHealthResponse(BaseModel):
    model_config = CAMEL_CONFIG

    provider: SsoProvider
    status: SsoConnectionStatus
    school_url_slug: str
    school_entry_url: str
    last_connection_error: str | None
    connection_checked_at: datetime | None
    #: When the school's OAuth credential stops working. Microsoft expires
    #: client secrets, and the first anyone knows is every teacher failing to
    #: sign in on a Monday morning.
    credential_expires_at: datetime | None = None
    #: Days until that happens, negative once it has. Computed here so every
    #: console shows the same number rather than three different roundings.
    credential_expires_in_days: int | None = None
    #: True inside the warning window, so a console has a condition to render
    #: rather than a date to interpret.
    credential_expiring_soon: bool = False
    reauthorised_at: datetime | None
    last_successful_sync_at: datetime | None
    next_scheduled_sync_at: datetime | None
    disconnected_at: datetime | None
    data_flow: list[SsoDataFlowCategoryResponse]

    @classmethod
    def from_health(
        cls,
        health: SsoConnectionHealth,
    ) -> "SsoConnectionHealthResponse":
        return cls(
            provider=health.provider,
            status=health.status,
            school_url_slug=health.school_url_slug,
            school_entry_url=health.school_entry_url,
            last_connection_error=health.last_connection_error,
            connection_checked_at=health.connection_checked_at,
            credential_expires_at=health.credential_expires_at,
            credential_expires_in_days=_days_until(health.credential_expires_at),
            credential_expiring_soon=_expiring_soon(health.credential_expires_at),
            reauthorised_at=health.reauthorised_at,
            last_successful_sync_at=health.last_successful_sync_at,
            next_scheduled_sync_at=health.next_scheduled_sync_at,
            disconnected_at=health.disconnected_at,
            data_flow=[
                SsoDataFlowCategoryResponse(
                    key=category.key,
                    description=category.description,
                    purpose=category.purpose,
                )
                for category in health.data_flow
            ],
        )


class RosterSyncIssueResponse(CamelResponse):
    id: UUID
    external_reference: str
    description: str
    resolution_hint: str | None


class RosterSyncRunResponse(CamelResponse):
    id: UUID
    provider: SsoProvider
    status: RosterSyncStatus
    imported_students: int
    imported_teachers: int
    missing_teacher_class_mappings: int
    failure_reason: str | None
    triggered_manually: bool
    started_at: datetime
    completed_at: datetime | None
    issues: list[RosterSyncIssueResponse]

    @classmethod
    def from_run(cls, run: RosterSyncRunView) -> "RosterSyncRunResponse":
        return cls(
            id=run.id,
            provider=run.provider,
            status=run.status,
            imported_students=run.imported_students,
            imported_teachers=run.imported_teachers,
            missing_teacher_class_mappings=run.missing_teacher_class_mappings,
            failure_reason=run.failure_reason,
            triggered_manually=run.triggered_manually,
            started_at=run.started_at,
            completed_at=run.completed_at,
            issues=[
                RosterSyncIssueResponse(
                    id=issue.id,
                    external_reference=issue.external_reference,
                    description=issue.description,
                    resolution_hint=issue.resolution_hint,
                )
                for issue in run.issues
            ],
        )


class RosterSyncHistoryResponse(CamelResponse):
    window_days: int
    successful_runs: int
    failed_runs: int
    runs: list[RosterSyncRunResponse]

    @classmethod
    def from_history(
        cls,
        history: RosterSyncHistory,
    ) -> "RosterSyncHistoryResponse":
        return cls(
            window_days=history.window_days,
            successful_runs=history.successful_runs,
            failed_runs=history.failed_runs,
            runs=[RosterSyncRunResponse.from_run(run) for run in history.runs],
        )


class SsoReauthorisationResponse(BaseModel):
    model_config = CAMEL_CONFIG

    provider: SsoProvider
    authorization_url: str
    school_entry_url: str

    @classmethod
    def from_reauthorisation(
        cls,
        reauthorisation: SsoReauthorisation,
    ) -> "SsoReauthorisationResponse":
        return cls(
            provider=reauthorisation.provider,
            authorization_url=reauthorisation.authorization_url,
            school_entry_url=reauthorisation.school_entry_url,
        )


class SsoDisconnectRequest(BaseModel):
    """Second of the two confirmations; the first is in the dashboard."""

    confirm: bool = Field(
        description=(
            "Must be true. Disconnecting stops new SSO sign-ins and pauses "
            "roster sync. No account is deleted and no data is removed."
        ),
    )


class SsoDisconnectionResponse(BaseModel):
    model_config = CAMEL_CONFIG

    provider: SsoProvider
    disconnected_at: datetime
    retained_user_count: int

    @classmethod
    def from_disconnection(
        cls,
        disconnection: SsoDisconnection,
    ) -> "SsoDisconnectionResponse":
        return cls(
            provider=disconnection.provider,
            disconnected_at=disconnection.disconnected_at,
            retained_user_count=disconnection.retained_user_count,
        )


def get_sso_service(request: Request) -> SsoService:
    service = getattr(request.app.state, "sso_service", None)
    if not isinstance(service, SsoService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "SSO is temporarily unavailable.",
            },
        )
    return service


SsoDependency = Annotated[SsoService, Depends(get_sso_service)]
ItSsoDependency = Annotated[
    PermissionSnapshot,
    Depends(RequireScope(PermissionScope.IT_SSO)),
]
ProviderQuery = Annotated[SsoProvider, Query()]


@router.get(
    "/schools/{school_slug}/sso/{provider}/start",
    response_model=SsoStartResponse,
)
async def start_sso(
    school_slug: str,
    provider: SsoProvider,
    service: SsoDependency,
) -> SsoStartResponse:
    try:
        return SsoStartResponse.from_start(
            await service.start(school_slug=school_slug, provider=provider)
        )
    except LookupError as error:
        raise _public_sso_error(error) from error


@router.post("/auth/sso/start", response_model=SsoStartResponse)
async def start_sso_alias(
    payload: SsoStartRequest,
    service: SsoDependency,
) -> SsoStartResponse:
    return await start_sso(payload.school_slug, payload.provider, service)


@router.get(
    "/auth/sso/{provider}/callback",
    response_model=SsoCallbackResponse,
)
async def sso_callback(
    provider: SsoProvider,
    service: SsoDependency,
    request: Request,
    code: str = Query(min_length=1),
    state: str = Query(min_length=3),
) -> SsoCallbackResponse | RedirectResponse:
    from nevo.sso import teacher_drive

    if teacher_drive.is_drive_state(state):
        return await _finish_teacher_drive(request, service, provider, code, state)
    try:
        school_slug, provider_from_state = state.split(":", maxsplit=1)
        if provider_from_state != provider.value:
            raise LookupError("SSO state does not match provider")
        result = await service.callback(
            school_slug=school_slug,
            provider=provider,
            code=code,
        )
    except (LookupError, ValueError) as error:
        await _tell_support(request, state, provider, error)
        raise _public_sso_error(error) from error
    return SsoCallbackResponse.from_result(result)


async def _finish_teacher_drive(
    request: Request, service: SsoService, provider: SsoProvider, code: str, state: str
) -> RedirectResponse:
    """S118: a teacher's own Drive or OneDrive, back from the consent screen.

    Back to the uploads screen either way: ?connected=<source> or
    ?connectError=<message>, so the screen says what happened.
    """

    from nevo.notifications.links import teacher_upload_url
    from nevo.sso import teacher_drive

    mailer = getattr(request.app.state, "email_delivery", None)
    base = str(getattr(mailer, "frontend_base_url", "") or "").rstrip("/")
    source = "google_drive" if provider is SsoProvider.GOOGLE else "onedrive"
    sessions = getattr(request.app.state, "db_sessions", None)
    if sessions is None:
        query = {"connectError": "Nevo could not save the connection. Try again."}
    else:
        try:
            async with sessions() as session:
                await teacher_drive.finish(
                    session, service, provider=provider, code=code, state=state
                )
            query = {"connected": source}
        except LookupError as error:
            query = {"connectError": str(error)}
        except Exception:
            logger.exception("Teacher %s connection failed", source)
            query = {"connectError": "The connection did not complete. Try again."}
    return RedirectResponse(teacher_upload_url(base, **query), status_code=303)


#: One email per school and provider per quarter hour: a broken connection
#: fails every teacher who tries, and support needs to hear once, promptly.
_SSO_ALERTS = Throttle(timedelta(minutes=15))


async def _tell_support(
    request: Request, state: str, provider: SsoProvider, error: Exception
) -> None:
    """S124: a school sign-in failing reaches someone at Nevo."""

    school_slug = state.split(":", maxsplit=1)[0][:80]
    if not _SSO_ALERTS.allow(f"{school_slug}:{provider.value}"):
        return
    alert = support_alert(getattr(request.app.state, "email_delivery", None))
    try:
        await alert(
            f"School sign-in failing: {school_slug} ({provider.value})",
            [
                "A school sign-in (SSO) failed. Teachers at this school may be locked out.",
                f"School: {school_slug}",
                f"Provider: {provider.value}",
                f"What they were told: {error}",
                "Further failures for this school are not emailed for 15 minutes.",
            ],
        )
    except Exception:
        logger.warning("SSO failure alert not sent", exc_info=True)


@router.get("/auth/sso/callback", response_model=SsoCallbackResponse)
async def sso_callback_alias(
    service: SsoDependency,
    request: Request,
    provider: ProviderQuery,
    code: str = Query(min_length=1),
    state: str = Query(min_length=3),
) -> SsoCallbackResponse | RedirectResponse:
    return await sso_callback(provider, service, request, code, state)


@router.post(
    "/schools/{school_slug}/sso/{provider}/roster-sync",
    response_model=SsoRosterSyncResponse,
)
async def sync_roster(
    school_slug: str,
    provider: SsoProvider,
    actor: ItSsoDependency,
    service: SsoDependency,
) -> SsoRosterSyncResponse:
    try:
        return SsoRosterSyncResponse.from_result(
            await service.sync_roster(
                school_slug=school_slug,
                provider=provider,
                expected_school_id=_school_id(actor),
                triggered_by_user_id=actor.user_id,
            )
        )
    except LookupError as error:
        raise _public_sso_error(error) from error


@router.get(
    "/admin/sso/status",
    response_model=SsoConnectionHealthResponse,
)
async def sso_connection_status(
    actor: ItSsoDependency,
    service: SsoDependency,
) -> SsoConnectionHealthResponse:
    try:
        health = await service.connection_health(_school_id(actor))
    except LookupError as error:
        raise _sso_not_configured(error) from error
    return SsoConnectionHealthResponse.from_health(health)


@router.get(
    "/admin/sso/roster-sync-history",
    response_model=RosterSyncHistoryResponse,
)
async def roster_sync_history(
    actor: ItSsoDependency,
    service: SsoDependency,
    window_days: int = Query(
        default=DEFAULT_SYNC_HISTORY_WINDOW_DAYS,
        ge=1,
        le=MAX_SYNC_HISTORY_WINDOW_DAYS,
    ),
) -> RosterSyncHistoryResponse:
    history = await service.sync_history(
        school_id=_school_id(actor),
        window_days=window_days,
    )
    return RosterSyncHistoryResponse.from_history(history)


@router.post(
    "/admin/sso/roster-sync",
    response_model=RosterSyncAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {"description": "Role is not permitted; the IT SSO scope is required"},
        409: {"description": "Single sign-on is disconnected for this school"},
    },
)
async def trigger_manual_roster_sync(
    actor: ItSsoDependency,
    service: SsoDependency,
) -> RosterSyncAcceptedResponse:
    """Start a roster sync. Poll ``pollUrl`` until it reports finished."""
    try:
        run_id = await service.start_roster_sync_for_school(
            school_id=_school_id(actor),
            triggered_by_user_id=actor.user_id,
        )
    except SsoDisconnectedError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "sso_disconnected", "message": str(error)},
        ) from error
    except LookupError as error:
        raise _sso_not_configured(error) from error
    return RosterSyncAcceptedResponse.started(run_id)


@router.get(
    "/admin/sso/roster-sync/{run_id}",
    response_model=RosterSyncRunResponse,
    responses={404: {"description": "Sync run not found in this school"}},
)
async def roster_sync_run(
    run_id: UUID,
    actor: ItSsoDependency,
    service: SsoDependency,
) -> RosterSyncRunResponse:
    """How a client observes one roster sync finishing.

    The same shape the history endpoint already returns, so a client that can
    render a past run can render a running one. It is finished when status
    leaves running.
    """
    run = await service.roster_sync_run(
        run_id=run_id,
        school_id=_school_id(actor),
    )
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "sync_run_not_found", "message": "Sync run not found."},
        )
    return RosterSyncRunResponse.from_run(run)


@router.post(
    "/admin/sso/reauthorise",
    response_model=SsoReauthorisationResponse,
)
async def reauthorise_sso(
    actor: ItSsoDependency,
    service: SsoDependency,
) -> SsoReauthorisationResponse:
    try:
        reauthorisation = await service.reauthorise(_school_id(actor))
    except LookupError as error:
        raise _sso_not_configured(error) from error
    return SsoReauthorisationResponse.from_reauthorisation(reauthorisation)


@router.post(
    "/admin/sso/disconnect",
    response_model=SsoDisconnectionResponse,
)
async def disconnect_sso(
    payload: SsoDisconnectRequest,
    actor: ItSsoDependency,
    service: SsoDependency,
) -> SsoDisconnectionResponse:
    if not payload.confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "confirmation_required",
                "message": (
                    "Confirm the disconnect to continue. Existing accounts "
                    "are kept and no data is removed."
                ),
            },
        )
    try:
        disconnection = await service.disconnect(
            school_id=_school_id(actor),
            disconnected_by_user_id=actor.user_id,
        )
    except LookupError as error:
        raise _sso_not_configured(error) from error
    return SsoDisconnectionResponse.from_disconnection(disconnection)


def _school_id(actor: PermissionSnapshot) -> UUID:
    if actor.school_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "missing_school_context",
                "message": "A school context is required.",
            },
        )
    return actor.school_id


def _sso_not_configured(error: Exception) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": "sso_not_configured",
            "message": str(error),
        },
    )


def _public_sso_error(error: Exception) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": "sso_unavailable",
            "message": str(error),
        },
    )

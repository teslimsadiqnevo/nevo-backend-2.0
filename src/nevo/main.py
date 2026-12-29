import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasicCredentials

from nevo.ai_gateway.config import AiGatewaySettings
from nevo.ai_gateway.wiring import build_ai_gateway
from nevo.api.admin import router as admin_router
from nevo.api.age_checks import router as age_check_router
from nevo.api.agreements import router as agreements_router
from nevo.api.ai_gateway import router as ai_gateway_router
from nevo.api.application_attention import router as application_attention_router
from nevo.api.ask_nevo import router as ask_nevo_router
from nevo.api.assurance import router as assurance_router
from nevo.api.auth import router as auth_router
from nevo.api.billing import router as billing_router
from nevo.api.calculation_support_review import router as calculation_support_router
from nevo.api.client_errors import router as client_errors_router
from nevo.api.consent import router as consent_router
from nevo.api.content import router as content_router
from nevo.api.deferred_media import router as deferred_media_router
from nevo.api.docs import (
    API_DESCRIPTION,
    OPENAPI_TAGS,
    SWAGGER_UI_PARAMETERS,
    stable_operation_id,
)
from nevo.api.email_confirmation import router as email_confirmation_router
from nevo.api.exports import router as exports_router
from nevo.api.exports import student_router as exports_student_router
from nevo.api.format_ops import router as format_ops_router
from nevo.api.frontend_unblockers import router as frontend_unblockers_router
from nevo.api.guardian_consent import router as guardian_consent_router
from nevo.api.harness_seed import router as harness_seed_router
from nevo.api.import_templates import router as import_templates_router
from nevo.api.individual_auth import router as individual_auth_router
from nevo.api.insights import router as insights_router
from nevo.api.intelligence import router as intelligence_router
from nevo.api.learning_readiness import router as learning_readiness_router
from nevo.api.learning_support import router as learning_support_router
from nevo.api.learning_support_records import router as learning_support_records_router
from nevo.api.lesson_contracts import STRIP_STUDENT_ANSWERS
from nevo.api.lesson_review import router as lesson_review_router
from nevo.api.licences import router as licences_router
from nevo.api.mastery import router as mastery_router
from nevo.api.mastery_read import router as mastery_read_router
from nevo.api.me_ask_nevo import router as me_ask_nevo_router
from nevo.api.me_billing import router as me_billing_router
from nevo.api.me_calibration import router as me_calibration_router
from nevo.api.me_mastery import router as me_mastery_router
from nevo.api.me_usage import router as me_usage_router
from nevo.api.media_ops import basic_auth, holds_api_shape_key, ops_access
from nevo.api.media_ops import router as media_ops_router
from nevo.api.onboarding import router as onboarding_router
from nevo.api.ops_learning_experience import router as ops_learning_experience_router
from nevo.api.ops_money_obligations import router as ops_money_obligations_router
from nevo.api.ops_outcomes import router as ops_outcomes_router
from nevo.api.ops_product_operations import router as ops_product_operations_router
from nevo.api.ops_term_report import router as ops_term_report_router
from nevo.api.out_of_school import router as out_of_school_router
from nevo.api.pagination import EXPOSED_HEADERS
from nevo.api.paper_work import router as paper_work_router
from nevo.api.parent_rights import router as parent_rights_router
from nevo.api.parent_updates import router as parent_updates_router
from nevo.api.parents import router as parent_router
from nevo.api.partner_inquiries import router as partner_inquiry_router
from nevo.api.partner_inquiries import tosse_router
from nevo.api.permissions import router as permission_router
from nevo.api.practice import router as practice_router
from nevo.api.probe import router as probe_router
from nevo.api.product_admin import router as product_admin_router
from nevo.api.product_auth import router as product_auth_router
from nevo.api.product_learning import router as product_learning_router
from nevo.api.providers import router as providers_router
from nevo.api.reports import router as reports_router
from nevo.api.request_context import set_request
from nevo.api.safeguarding_review import router as safeguarding_review_router
from nevo.api.safety_retention import router as safety_retention_router
from nevo.api.scheduler import router as scheduler_router
from nevo.api.school_results import router as school_results_router
from nevo.api.segment_edits import router as segment_edits_router
from nevo.api.signals import router as signals_router
from nevo.api.sso import router as sso_router
from nevo.api.student_entry import router as student_entry_router
from nevo.api.subjects import router as subjects_router
from nevo.api.support import router as support_router
from nevo.api.teacher_assignments import router as teacher_assignment_router
from nevo.api.transformation_metrics import router as transformation_metrics_router
from nevo.api.written_consent import router as written_consent_router
from nevo.api.year_end import router as year_end_router
from nevo.ask_nevo.wiring import build_ask_nevo_service
from nevo.assignments.wiring import build_assignment_service
from nevo.attention_flags.wiring import build_attention_flag_detection_service
from nevo.auth.config import AuthSettings
from nevo.auth.parent_codes import ParentLoginCodes
from nevo.auth.wiring import build_auth_service, build_credential_hasher
from nevo.billing.email_worker import BillingEmailWorker
from nevo.billing.issuance import InvoiceIssuanceService
from nevo.billing.wiring import build_billing_service
from nevo.class_roster.wiring import build_class_roster_service
from nevo.consent.config import ConsentSettings
from nevo.consent.wiring import build_consent_service
from nevo.consent.worker import ConsentDeliveryWorker
from nevo.content_parsing.deferred_media import DeferredMediaWorker
from nevo.content_parsing.upload_worker import UploadParsingWorker
from nevo.content_parsing.wiring import build_content_parsing_service
from nevo.core.config import get_settings
from nevo.db.session import create_engine, create_session_factory
from nevo.e2e_fixtures.wiring import build_e2e_fixtures_service
from nevo.exports.wiring import build_iep_export_service
from nevo.feedback.wiring import build_feedback_service
from nevo.insights.wiring import build_insights_service
from nevo.intelligence.wiring import (
    build_accommodation_inference_service,
    build_adaptation_engine_service,
    build_adaptation_event_log_service,
    build_ndpa_compliance_audit_service,
    build_scaffold_fading_service,
)
from nevo.learner_profile_summary.wiring import build_learner_profile_summary_service
from nevo.learner_profiles.post_lesson_worker import PostLessonProcessingWorker
from nevo.learner_profiles.wiring import (
    build_post_lesson_profile_update_service,
)
from nevo.mastery.wiring import build_mastery_service
from nevo.notification_inbox.wiring import build_notification_inbox_service
from nevo.notifications.branding import LOGO_PATH, LOGO_ROUTE
from nevo.notifications.email import EmailSettings, ResendEmailDelivery
from nevo.notifications.worker import NotificationEmailWorker
from nevo.ops.config import OpsSettings
from nevo.ops.jobs import ScheduledJobRunner
from nevo.ops.provider_health import (
    LESSON_AUDIO,
    LESSON_IMAGES,
    PROVIDERS,
    needs_a_human_with_a_card,
)
from nevo.ops.scheduled_jobs import build_scheduled_jobs
from nevo.ops.schema_version import schema_state, warn_if_behind
from nevo.ops.support_alerts import support_alert
from nevo.ops.wiring import build_heartbeat_loop, build_self_ping_loop
from nevo.parents.wiring import build_parent_insight_service
from nevo.partner_inquiries.wiring import build_partner_inquiry_service
from nevo.payments.wiring import build_payment_service
from nevo.permissions.wiring import build_permission_service
from nevo.personal_settings.wiring import build_personal_settings_service
from nevo.pin_change.wiring import build_pin_change_service
from nevo.pin_reset.wiring import build_pin_reset_service
from nevo.retention.service import RetentionService
from nevo.safety.alerts import SafeguardingAlerts
from nevo.safety.child_wording import guard as child_wording_guard
from nevo.safety.records import SealedStorage
from nevo.scheduler.wiring import build_scheduler_service
from nevo.school_analytics.wiring import build_school_analytics_service
from nevo.school_profile.wiring import build_school_profile_service
from nevo.school_registration.wiring import build_school_registration_service
from nevo.schools.wiring import build_school_lookup_service
from nevo.shared_devices.wiring import build_shared_device_service
from nevo.signal_events.wiring import build_signal_ingestion_service
from nevo.sso.config import SsoSettings
from nevo.sso.wiring import build_sso_service
from nevo.storage.wiring import build_lesson_media_service
from nevo.student_roster.wiring import build_student_roster_service
from nevo.student_support_requests.wiring import build_student_support_request_service
from nevo.teacher_assignments.wiring import build_teacher_assignment_service
from nevo.teacher_directory.wiring import build_teacher_directory_service

logger = logging.getLogger(__name__)

#: When this process started. Not when the deploy happened - a restart moves
#: it - but it is what tells a check that the service came back up after the
#: deploy it is gating, rather than having been up all along.
_STARTED_AT = datetime.now(UTC).isoformat()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Background work belongs to one process, and it is not the one serving
    # requests. Every worker is still *built* here, because routes read the
    # same services; only starting the poll loop is withheld. See
    # Settings.run_background_workers for why.
    started_background: list[object] = []

    def start_background(worker):
        if settings.run_background_workers:
            worker.start()
            started_background.append(worker)
        return worker

    settings.assert_database_target_allowed()
    engine = create_engine(settings.database_url)
    sessions = create_session_factory(engine)
    app.state.db_sessions = sessions
    app.state.db_engine = engine
    # Said once, at boot, in the log a deploy is read from. A schema behind the
    # code fails at the first write and nowhere earlier, which is how a
    # deployment ran for two days writing a column the database did not have.
    app.state.schema_state = await warn_if_behind(engine)
    # Said at every boot while it is off, because it is meant to be
    # temporary and the only thing that makes it visible is this line.
    # Off means answerKey, acceptedAnswers and explanation reach a
    # child's device; nothing else in the logs or the API shows that.
    if not STRIP_STUDENT_ANSWERS:
        logger.warning(
            "STRIP_STUDENT_ANSWERS is off: online student lessons ship answer "
            "keys, accepted answers and explanations to the child's device. "
            "This is a temporary measure from 8 November pending the student "
            "app release that renders a check with no key. Set "
            "STRIP_STUDENT_ANSWERS=true once that is live."
        )
    auth_settings = AuthSettings()  # type: ignore[call-arg]
    credential_hasher = build_credential_hasher(auth_settings)
    app.state.auth_service = build_auth_service(
        sessions,
        auth_settings,
        credential_hasher=credential_hasher,
    )
    app.state.credential_hasher = credential_hasher
    app.state.school_lookup_service = build_school_lookup_service(sessions)
    app.state.pin_reset_service = build_pin_reset_service(sessions)
    app.state.pin_change_service = build_pin_change_service(sessions)
    app.state.school_registration_service = build_school_registration_service(sessions)
    app.state.personal_settings_service = build_personal_settings_service(sessions)
    app.state.feedback_service = build_feedback_service(sessions)
    app.state.notification_inbox_service = build_notification_inbox_service(sessions)
    app.state.school_profile_service = build_school_profile_service(sessions)
    app.state.teacher_directory_service = build_teacher_directory_service(sessions)
    app.state.class_roster_service = build_class_roster_service(sessions)
    app.state.student_roster_service = build_student_roster_service(sessions)
    app.state.assignment_service = build_assignment_service(sessions)
    app.state.school_analytics_service = build_school_analytics_service(sessions)
    app.state.student_support_request_service = build_student_support_request_service(sessions)
    app.state.shared_device_service = build_shared_device_service(sessions)
    app.state.e2e_fixtures_service = build_e2e_fixtures_service(sessions)
    app.state.learner_profile_summary_service = build_learner_profile_summary_service(sessions)
    app.state.email_delivery = ResendEmailDelivery(EmailSettings())
    app.state.notification_email_worker = NotificationEmailWorker(
        sessions=sessions,
        delivery=app.state.email_delivery,
    )
    start_background(app.state.notification_email_worker)
    app.state.billing_email_worker = BillingEmailWorker(sessions, app.state.email_delivery)
    start_background(app.state.billing_email_worker)
    app.state.permission_service = build_permission_service(
        sessions,
        credential_hasher=credential_hasher,
        session_pepper=auth_settings.auth_session_pepper.get_secret_value(),
    )
    app.state.billing_service = build_billing_service(sessions)
    app.state.payment_service = build_payment_service(sessions)
    app.state.teacher_assignment_service = build_teacher_assignment_service(sessions)
    consent_settings = ConsentSettings()
    app.state.consent_service = build_consent_service(
        sessions,
        token_pepper=auth_settings.auth_session_pepper.get_secret_value(),
        public_base_url=str(consent_settings.public_base_url),
    )
    app.state.parent_insight_service = build_parent_insight_service(
        sessions,
        consent=app.state.consent_service,
    )
    app.state.parent_login_codes = ParentLoginCodes(
        sessions,
        pepper=auth_settings.auth_session_pepper.get_secret_value(),
    )
    app.state.consent_delivery_worker = ConsentDeliveryWorker(
        sessions=sessions,
        email=app.state.email_delivery,
    )
    start_background(app.state.consent_delivery_worker)
    app.state.sealed_storage = SealedStorage()
    app.state.safeguarding_alerts = SafeguardingAlerts(
        sessions, app.state.email_delivery, app.state.sealed_storage
    )
    if settings.run_background_workers:
        app.state.safeguarding_alerts.start()
        started_background.append(app.state.safeguarding_alerts)
    app.state.ai_gateway = build_ai_gateway(
        sessions,
        AiGatewaySettings(),
    )
    app.state.sso_service = build_sso_service(
        sessions,
        auth_settings,
        SsoSettings(),
    )
    app.state.ask_nevo_service = build_ask_nevo_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.iep_export_service = build_iep_export_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.content_parsing_service = build_content_parsing_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.upload_parsing_worker = UploadParsingWorker(
        sessions,
        app.state.content_parsing_service,
        alert=support_alert(app.state.email_delivery),
    )
    start_background(app.state.upload_parsing_worker)
    app.state.deferred_media_worker = None
    if settings.run_deferred_media_worker:
        app.state.deferred_media_worker = DeferredMediaWorker(
            sessions, app.state.content_parsing_service
        )
        start_background(app.state.deferred_media_worker)
    app.state.lesson_media_service = build_lesson_media_service()
    app.state.post_lesson_profile_update_service = build_post_lesson_profile_update_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.attention_flag_detection_service = build_attention_flag_detection_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.accommodation_inference_service = build_accommodation_inference_service(sessions)
    app.state.post_lesson_worker = PostLessonProcessingWorker(
        sessions=sessions,
        profile_service=app.state.post_lesson_profile_update_service,
        flag_service=app.state.attention_flag_detection_service,
        accommodation_service=app.state.accommodation_inference_service,
    )
    start_background(app.state.post_lesson_worker)
    app.state.adaptation_engine_service = build_adaptation_engine_service(
        sessions,
        app.state.ai_gateway,
    )
    app.state.scaffold_fading_service = build_scaffold_fading_service(sessions)
    app.state.adaptation_event_log_service = build_adaptation_event_log_service(sessions)
    app.state.ndpa_compliance_audit_service = build_ndpa_compliance_audit_service(sessions)
    app.state.insights_service = build_insights_service(sessions)
    app.state.mastery_service = build_mastery_service(sessions)
    app.state.scheduler_service = build_scheduler_service(sessions)
    app.state.signal_ingestion_service = build_signal_ingestion_service(
        sessions,
    )
    app.state.partner_inquiry_service = build_partner_inquiry_service(
        sessions,
        delivery=app.state.email_delivery,
    )
    from nevo.storage.wiring import build_consent_storage, build_supabase_storage

    app.state.retention_service = RetentionService(
        sessions,
        storage=build_supabase_storage(),
        consent_storage=build_consent_storage(),
        receipt_key=auth_settings.auth_session_pepper.get_secret_value(),
    )

    async def charge_renewals() -> str:
        from nevo.me.renewals import charge_due_renewals

        return await charge_due_renewals(
            sessions, app.state.payment_service, getattr(app.state, "email_delivery", None)
        )

    app.state.scheduled_job_runner = ScheduledJobRunner(
        sessions=sessions,
        jobs=build_scheduled_jobs(
            sessions=sessions,
            retention_service=app.state.retention_service,
            scheduler_service=app.state.scheduler_service,
            sso_service=app.state.sso_service,
            issuance_service=InvoiceIssuanceService(sessions),
            content_parsing_service=app.state.content_parsing_service,
            email_delivery=getattr(app.state, "email_delivery", None),
            charge_renewals=charge_renewals,
        ),
    )
    start_background(app.state.scheduled_job_runner)
    ops_settings = OpsSettings()
    app.state.self_ping_loop = build_self_ping_loop(ops_settings)
    start_background(app.state.self_ping_loop)
    app.state.heartbeat_loop = build_heartbeat_loop(sessions, ops_settings)
    start_background(app.state.heartbeat_loop)
    try:
        yield
    finally:
        # Only what actually started, and in reverse order, so a worker is
        # never asked to stop something it never began. On the API dyno this
        # list is empty.
        for worker in reversed(started_background):
            await worker.stop()
        await app.state.ai_gateway.close()
        from nevo.ops.media_usage import close_ledger

        await close_ledger()
        await engine.dispose()


app = FastAPI(
    title="Nevo Backend API",
    summary="Functional learning platform backend for Nevo.",
    description=API_DESCRIPTION,
    version="2.0.0",
    lifespan=lifespan,
    # Served by the routes under "The API's own docs" below, so production
    # can ask for the ops key first.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    openapi_tags=OPENAPI_TAGS,
    swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
    generate_unique_id_function=stable_operation_id,
)
settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=EXPOSED_HEADERS,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    del request
    errors = [
        {
            "type": item["type"],
            "location": list(item["loc"]),
            "message": item["msg"],
        }
        for item in error.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": "validation_error",
                "message": "Request validation failed.",
                "errors": errors,
            }
        },
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, error: Exception) -> JSONResponse:
    """Give a fault a name both sides can say out loud.

    An unhandled error returned a bare 500 with no body, so "we saw two
    unexplained 500s" was the most anybody could report and the only way to
    match it to a log line was the clock. Each one now carries an id that is
    also in the log, alongside the method and path.

    The id is all that goes out. The message and the traceback stay in the
    log, because the person reading a 500 in a browser is a teacher.
    """

    incident = uuid4().hex[:12]
    logger.exception(
        "Unhandled error %s on %s %s",
        incident,
        request.method,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "code": "unexpected_error",
                "message": (
                    "Something went wrong at our end. Nothing you did caused "
                    "it. Quote this reference if you tell us: " + incident
                ),
                "incidentId": incident,
            }
        },
    )


# Nothing diagnostic or evaluative reaches a learner: nevo.safety.child_wording.
app.middleware("http")(child_wording_guard)


@app.middleware("http")
async def request_timing(request: Request, call_next):  # type: ignore[no-untyped-def]
    # What is being asked for, for the rules that need to know a read from a
    # write and cannot be handed the request themselves.
    set_request(request.method, request.url.path, request.headers.get("user-agent"))
    started_at = perf_counter()
    response = await call_next(request)
    duration_ms = (perf_counter() - started_at) * 1000
    response.headers["Server-Timing"] = f"app;dur={duration_ms:.1f}"
    response.headers["X-Nevo-Request-Duration-Ms"] = f"{duration_ms:.1f}"
    if duration_ms >= 1000:
        logger.warning(
            "Slow request method=%s path=%s status=%s duration_ms=%.1f",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
    return response


app.include_router(safety_retention_router)
app.include_router(admin_router)
app.include_router(application_attention_router)
app.include_router(assurance_router)
app.include_router(ai_gateway_router)
app.include_router(age_check_router)
app.include_router(ask_nevo_router)
app.include_router(client_errors_router)
app.include_router(auth_router)
app.include_router(individual_auth_router)
app.include_router(guardian_consent_router)
app.include_router(me_usage_router)
app.include_router(me_ask_nevo_router)
app.include_router(me_billing_router)
app.include_router(me_mastery_router)
app.include_router(mastery_read_router)
app.include_router(me_calibration_router)
app.include_router(billing_router)
app.include_router(consent_router)
app.include_router(content_router)
app.include_router(exports_router)
app.include_router(exports_student_router)
app.include_router(year_end_router)
app.include_router(segment_edits_router)
app.include_router(calculation_support_router)
app.include_router(parent_updates_router)
app.include_router(frontend_unblockers_router)
app.include_router(intelligence_router)
app.include_router(insights_router)
app.include_router(mastery_router)
app.include_router(learning_readiness_router)
app.include_router(parent_router)
app.include_router(parent_rights_router)
app.include_router(partner_inquiry_router)
app.include_router(tosse_router)
app.include_router(permission_router)
app.include_router(product_admin_router)
app.include_router(product_auth_router)
app.include_router(product_learning_router)
app.include_router(scheduler_router)
app.include_router(signals_router)
app.include_router(email_confirmation_router)
app.include_router(lesson_review_router)
app.include_router(onboarding_router)
app.include_router(out_of_school_router)
app.include_router(paper_work_router)
app.include_router(practice_router)
app.include_router(learning_support_router)
app.include_router(learning_support_records_router)
app.include_router(student_entry_router)
app.include_router(transformation_metrics_router)
app.include_router(written_consent_router)
app.include_router(import_templates_router)
app.include_router(probe_router)
app.include_router(subjects_router)
app.include_router(support_router)
app.include_router(sso_router)
app.include_router(teacher_assignment_router)
app.include_router(media_ops_router)
app.include_router(safeguarding_review_router)
app.include_router(ops_outcomes_router)
app.include_router(ops_learning_experience_router)
app.include_router(ops_product_operations_router)
app.include_router(ops_money_obligations_router)
app.include_router(ops_term_report_router)
app.include_router(school_results_router)
app.include_router(format_ops_router)
app.include_router(harness_seed_router)
app.include_router(licences_router)
app.include_router(providers_router)
app.include_router(agreements_router)
app.include_router(reports_router)
app.include_router(deferred_media_router)


@app.get(LOGO_ROUTE, include_in_schema=False)
async def email_logo() -> FileResponse:
    """The logo every email shows. Public, and cached for a day."""

    return FileResponse(
        LOGO_PATH, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"}
    )


#: What /health tells anyone. The deploy check needs commit and schema; the
#: rest names the database host, region and projects, payment mode and
#: provider failures, which are for us.
PUBLIC_HEALTH = ("status", "commit", "schema")


@app.get("/health", tags=["system"])
async def health(request: Request, response: Response) -> dict[str, str]:
    """Liveness for anyone; the full picture for the ops key.

    Without the key: status, commit and schema - enough for the deploy check
    and an uptime monitor. With X-Nevo-Ops-Key (or basic auth as "ops"), the
    same key as the media usage reports, whether the optional integrations
    are actually wired. A missing provider key does not stop the app serving
    traffic, so it used to be invisible: AI answers quietly degraded to the
    rule-based fallback and looked like a bad model rather than an unset
    variable. These flags make that legible without reading the audit tables.
    """
    from nevo.api.media_ops import holds_ops_key

    full = await _health_detail(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Authorization, X-Nevo-Ops-Key"
    if holds_ops_key(request):
        return full
    return {key: full[key] for key in PUBLIC_HEALTH}


# The API's own docs. Anyone could read the full map of every endpoint at
# /docs and /openapi.json until 17 December 2026. In production they now ask
# for the ops key, the same way /health/details does: a browser gets a Basic
# challenge (username "ops", password the ops key) and sends it on for the
# rest of the session, which covers the /openapi.json the docs page fetches.
# X-Nevo-Ops-Key works too. Off production they stay open, as before.
DOCS_URL = "/docs"
REDOC_URL = "/redoc"
OPENAPI_URL = "/openapi.json"
OAUTH2_REDIRECT_URL = "/docs/oauth2-redirect"


def docs_need_ops_key() -> bool:
    return get_settings().is_production_runtime


def docs_access(
    response: Response,
    key: Annotated[str | None, Header(alias="X-Nevo-Ops-Key")] = None,
    basic: Annotated[HTTPBasicCredentials | None, Depends(basic_auth)] = None,
) -> None:
    if docs_need_ops_key():
        ops_access(response, key, basic)


def api_shape_access(
    response: Response,
    key: Annotated[str | None, Header(alias="X-Nevo-Ops-Key")] = None,
    basic: Annotated[HTTPBasicCredentials | None, Depends(basic_auth)] = None,
) -> None:
    """/openapi.json also opens to the frontend CI's login ("ci"), which
    checks its client against it on every pull request and opens nothing else."""
    if not holds_api_shape_key(basic):
        docs_access(response, key, basic)


def _unshared[R: Response](response: R) -> R:
    # These routes build their own response, so the headers ops_access puts on
    # the injected one never reach the browser. No cache keeps the docs.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Authorization, X-Nevo-Ops-Key"
    return response


@app.get(OPENAPI_URL, include_in_schema=False, dependencies=[Depends(api_shape_access)])
async def openapi_schema() -> JSONResponse:
    return _unshared(JSONResponse(app.openapi()))


@app.get(DOCS_URL, include_in_schema=False, dependencies=[Depends(docs_access)])
async def swagger_ui() -> HTMLResponse:
    return _unshared(
        get_swagger_ui_html(
            openapi_url=OPENAPI_URL,
            title=f"{app.title} - Swagger UI",
            oauth2_redirect_url=OAUTH2_REDIRECT_URL,
            swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
        )
    )


@app.get(OAUTH2_REDIRECT_URL, include_in_schema=False, dependencies=[Depends(docs_access)])
async def swagger_ui_redirect() -> HTMLResponse:
    return _unshared(get_swagger_ui_oauth2_redirect_html())


@app.get(REDOC_URL, include_in_schema=False, dependencies=[Depends(docs_access)])
async def redoc() -> HTMLResponse:
    return _unshared(get_redoc_html(openapi_url=OPENAPI_URL, title=f"{app.title} - ReDoc"))


@app.get("/ops/dashboard", include_in_schema=False)
async def ops_dashboard() -> RedirectResponse:
    """The ops dashboard's short address. The dashboard asks for the ops key."""
    return RedirectResponse(app.url_path_for("operations_overview"), status_code=307)


@app.get("/health/details", tags=["system"], dependencies=[Depends(ops_access)])
async def health_details(request: Request) -> dict[str, str]:
    """The full /health, for a person in a browser.

    Opened without the ops key it answers 401 with a Basic challenge, so the
    browser asks for a username and password: "ops", and the ops key. The
    browser then sends them itself for the rest of the session. X-Nevo-Ops-Key
    works too, as everywhere the ops key does.
    """
    return await _health_detail(request)


async def _health_detail(request: Request) -> dict[str, str]:
    settings = get_settings()
    ai_gateway = getattr(request.app.state, "ai_gateway", None)
    payments = getattr(request.app.state, "payment_service", None)
    media = getattr(request.app.state, "lesson_media_service", None)
    email = getattr(request.app.state, "email_delivery", None)
    parsing = getattr(request.app.state, "content_parsing_service", None)
    engine = getattr(request.app.state, "db_engine", None)
    # Re-read rather than reported from boot: a migration applied by hand
    # while the service is up should show here without a restart.
    schema = (
        await schema_state(engine)
        if engine is not None
        else {"state": "unknown", "expected": None, "applied": None, "error": None}
    )
    return {
        "status": "ok",
        # Which build is answering. Baked into the image by the Dockerfile at
        # build time; the Render variables stay as a fallback for anything
        # still deployed there.
        #
        # Yinka, 11 November: without it the deploy check cannot tell whether
        # it is reading the version that was just deployed or the one before
        # it, which makes a green check meaningless on a slow rollout. The
        # Render variables alone could not do that job once the service moved
        # to Heroku: they survived as config and kept naming a build from
        # before the move, so a correct deploy read as the wrong one.
        # A build Heroku runs itself (git push with heroku.yml) cannot be
        # handed DEPLOY_COMMIT, so the dyno metadata Heroku sets is next.
        "commit": os.environ.get("DEPLOY_COMMIT")
        or os.environ.get("HEROKU_SLUG_COMMIT", "")[:7]
        or os.environ.get("RENDER_GIT_COMMIT", ""),
        "branch": os.environ.get("DEPLOY_BRANCH") or os.environ.get("RENDER_GIT_BRANCH", ""),
        "deployedAt": _STARTED_AT,
        #: Which process answered, so a slow reply can be pinned to a dyno.
        "processRole": settings.process_role,
        #: "running" only where the loops actually run. The API dyno cannot
        #: see the worker dyno, so it says so rather than reporting
        #: "disabled" and reading like an outage.
        "deferredMediaWorker": (
            ("running" if getattr(request.app.state, "deferred_media_worker", None) else "disabled")
            if settings.run_background_workers
            else "separate_process"
        ),
        #: up_to_date, behind, or unknown. "behind" means some writes will
        #: fail at the database however healthy everything else looks.
        "schema": str(schema["state"]),
        "schemaExpected": str(schema["expected"] or ""),
        "schemaApplied": str(schema["applied"] or ""),
        #: Why the revision could not be read, when that is the answer. The
        #: exception's class name, not its message, which can carry the
        #: connection string. "unreachable" with this set means the database
        #: is not answering - a blank applied revision on its own read as a
        #: migration waiting to be run, and cost sixteen hours on 6 November.
        "schemaError": str(schema.get("error") or ""),
        "ai": "configured" if getattr(ai_gateway, "configured", False) else "fallback_only",
        "payments": "configured" if getattr(payments, "configured", False) else "not_configured",
        #: Which Paystack key is in use (PAYSTACK_MODE): "live" takes real
        #: money, "test" takes only Paystack's test cards.
        "paymentsMode": str(getattr(getattr(payments, "settings", None), "mode", "unknown")),
        # Whether this environment has been given the real receiving account,
        # or is still showing the placeholder. The real number lives only in
        # the deployed environment now, which is the right place for it and
        # also a thing that can silently not be set - and a school paying
        # fees into ten zeroes is the most expensive failure in the product.
        # So it is on the one screen an administrator looks at. SCRUM-205.
        "bankDetails": _bank_details_state(),
        "media": "configured" if getattr(media, "configured", False) else "not_configured",
        "email": "configured" if getattr(email, "configured", False) else "not_configured",
        # Whether a lesson parse will draw images and record narration, which
        # is the difference between a ten-second parse and a several-minute
        # one. It was previously only discoverable by timing a parse.
        "lessonImages": _generator_state(parsing, "_visual_generation"),
        "lessonAudio": _generator_state(parsing, "_audio_generation"),
        # Whether a key is set says nothing about whether the provider accepts
        # it. These two read "configured" through three days in which every
        # image call was refused for want of credit and every audio call
        # answered 401, so the one screen an administrator looks at was green
        # while the feature was dead. working / failing / unknown, from what
        # the last real call actually did.
        "lessonImagesLastCall": PROVIDERS.state(LESSON_IMAGES),
        "lessonAudioLastCall": PROVIDERS.state(LESSON_AUDIO),
        "lessonImagesLastFailure": PROVIDERS.last_failure(LESSON_IMAGES) or "",
        "lessonAudioLastFailure": PROVIDERS.last_failure(LESSON_AUDIO) or "",
        # When we last heard anything, so a state is never read without its
        # age. Empty means nothing has called the provider since this process
        # started, which is not the same as working.
        "lessonImagesLastCallAt": PROVIDERS.last_call_at(LESSON_IMAGES),
        "lessonAudioLastCallAt": PROVIDERS.last_call_at(LESSON_AUDIO),
        # Which kind of broken, because the remedy differs. A failing
        # provider may be back in ten minutes; one out of credit needs
        # somebody to pay, and until they do every lesson uploaded loses
        # that feature. Empty when it is not failing at all.
        "lessonImagesFailureKind": _failure_kind(LESSON_IMAGES),
        "lessonAudioFailureKind": _failure_kind(LESSON_AUDIO),
        # Which database this process is actually using. DATABASE_URL is set
        # by hand per environment, so what a running service connected to was
        # not knowable from outside without the dashboard - a whole day went
        # on guessing whether the migrated project was live. Host, project ref
        # and region only: no user, no password, no database name.
        **{
            f"database{key[0].upper()}{key[1:]}": value
            for key, value in get_settings().database_identity.items()
        },
        # And where the files are. Set by SUPABASE_URL, separately from
        # DATABASE_URL, so the two can point at different projects and each
        # look fine on its own - lessons in one, their pictures and audio in
        # the other. matchesDatabase is the field worth watching.
        **{
            f"storage{key[0].upper()}{key[1:]}": value
            for key, value in get_settings().storage_identity.items()
        },
        # storageIsExpectedProject is the one to watch once the database
        # moves to Render: the files stay on Supabase deliberately, so
        # storageMatchesDatabase is false by design from then on.
    }


def _failure_kind(provider: str) -> str:
    """``out_of_credit``, ``service``, or empty when the provider is fine."""
    detail = PROVIDERS.last_failure(provider)
    if detail is None:
        return ""
    return "out_of_credit" if needs_a_human_with_a_card(detail) else "service"


def _bank_details_state() -> str:
    """ "configured" once this environment holds the real account number."""

    from nevo.billing.config import BankTransferSettings

    settings = BankTransferSettings()
    if settings.account_number == BankTransferSettings.PLACEHOLDER_ACCOUNT_NUMBER:
        return "placeholder"
    return "configured"


def _generator_state(service: object, attribute: str) -> str:
    generator = getattr(service, attribute, None)
    return "configured" if getattr(generator, "configured", False) else "not_configured"


def custom_openapi() -> dict[str, object]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        summary=app.summary,
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    components["HTTPValidationError"] = {
        "type": "object",
        "required": ["detail"],
        "properties": {
            "detail": {
                "type": "object",
                "required": ["code", "message", "errors"],
                "properties": {
                    "code": {"type": "string", "const": "validation_error"},
                    "message": {"type": "string"},
                    "errors": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["type", "location", "message"],
                            "properties": {
                                "type": {"type": "string"},
                                "location": {
                                    "type": "array",
                                    "items": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                                },
                                "message": {"type": "string"},
                            },
                        },
                    },
                },
            }
        },
    }
    _document_session_failures(schema)
    app.openapi_schema = schema
    return schema


#: What the session dependency can refuse a request with. These were reachable
#: from day one and named nowhere, so a client had to treat the set as open and
#: fall back to a generic message - and "paused" is the worst of the four to
#: guess wrong at, because the child reads it as their own mistake.
SESSION_FAILURE_CODES = (
    "session_expired when the session has simply run out, "
    "session_revoked when somebody signed this device out, "
    "session_replaced when the same account signed in somewhere else, "
    "account_paused when the account has been suspended, "
    "account_closed when the account has been closed. "
    "invalid_session covers a token that was never valid."
)


def _document_session_failures(schema: dict[str, object]) -> None:
    """Say what a 401 means on every operation that can raise one.

    The codes come from the dependency every authenticated operation shares,
    so writing them inline would mean the same sentence on a hundred and
    seventy handlers. An operation that documents its own 401 already - the
    login endpoints, which fail for different reasons - is left alone.
    """

    paths = schema.get("paths", {})
    assert isinstance(paths, dict)
    for item in paths.values():
        for operation in item.values():
            if not isinstance(operation, dict) or not operation.get("security"):
                continue
            responses = operation.setdefault("responses", {})
            if "401" in responses:
                continue
            responses["401"] = {"description": SESSION_FAILURE_CODES}


app.openapi = custom_openapi  # type: ignore[method-assign]

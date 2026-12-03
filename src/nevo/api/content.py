from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.auth import PrincipalDependency
from nevo.api.consent import require_learning_consent_if_student
from nevo.api.dependencies import DatabaseSession
from nevo.api.product_common import require_school_actor
from nevo.domain.content_parsing.entities import (
    ContentParseRequest,
    ParseRunState,
    SourcePage,
)
from nevo.content_parsing.failures import failure_code
from nevo.content_parsing.service import ContentParsingService
from nevo.db.models.content import Lesson, LessonSegment
from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.domain.intelligence.vocabulary import (
    ContentParseStatus,
    LessonSourceType,
)
from nevo.storage import InvalidMediaPathError, LessonMediaService, StorageError

router = APIRouter(prefix="/api/content", tags=["content"])


class SourcePageRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    page_number: int = Field(alias="pageNumber", ge=1)
    text: str = Field(min_length=1)


class ParseContentRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(min_length=1, max_length=255)
    source_type: LessonSourceType = Field(alias="sourceType")
    source_text: str | None = Field(default=None, alias="sourceText")
    pages: list[SourcePageRequest] = Field(default_factory=list, max_length=2_000)
    source_metadata: dict[str, object] = Field(
        default_factory=dict,
        alias="sourceMetadata",
    )

    @model_validator(mode="after")
    def require_source_material(self) -> "ParseContentRequest":
        if self.source_text and self.source_text.strip():
            return self
        if self.pages:
            return self
        if self.source_metadata.get("importReference"):
            return self
        raise ValueError("sourceText, pages, or sourceMetadata.importReference is required")


def get_content_parsing_service(request: Request) -> ContentParsingService:
    service = getattr(request.app.state, "content_parsing_service", None)
    if not isinstance(service, ContentParsingService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Content parsing is temporarily unavailable.",
            },
        )
    return service


ContentParsingDependency = Annotated[
    ContentParsingService,
    Depends(get_content_parsing_service),
]


def get_lesson_media_service(request: Request) -> LessonMediaService:
    service = getattr(request.app.state, "lesson_media_service", None)
    if not isinstance(service, LessonMediaService) or not service.configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "service_unavailable",
                "message": "Lesson media storage is not configured.",
            },
        )
    return service


LessonMediaDependency = Annotated[
    LessonMediaService,
    Depends(get_lesson_media_service),
]


class MediaUrlRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    storage_path: str = Field(alias="storagePath", min_length=1, max_length=512)


class MediaUrlResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    storage_path: str = Field(alias="storagePath")
    url: str
    expires_in_seconds: int | None = Field(alias="expiresInSeconds")


class ParseAcceptedResponse(BaseModel):
    """What starting a parse hands back, and how to watch it finish.

    A parse is minutes of image generation and speech synthesis. It used to
    be answered synchronously, which meant every proxy in front of the API
    hung up before it finished - and a hang-up on work that is still running
    looks exactly like a backend that never answers.
    """

    model_config = ConfigDict(populate_by_name=True)

    lesson_id: UUID = Field(alias="lessonId")
    parse_run_id: UUID = Field(alias="parseRunId")
    status: ContentParseStatus
    #: Poll this until status leaves processing.
    poll_url: str = Field(alias="pollUrl")

    @classmethod
    def started(cls, *, lesson_id: UUID, parse_run_id: UUID) -> "ParseAcceptedResponse":
        return cls(
            lessonId=lesson_id,
            parseRunId=parse_run_id,
            status=ContentParseStatus.PROCESSING,
            pollUrl=f"/api/content/parse-runs/{parse_run_id}",
        )


class ParseRunResponse(BaseModel):
    """Where a parse has got to."""

    model_config = ConfigDict(populate_by_name=True)

    parse_run_id: UUID = Field(alias="parseRunId")
    lesson_id: UUID = Field(alias="lessonId")
    status: ContentParseStatus
    #: True once status is terminal, so a client can stop polling on one field.
    finished: bool
    started_at: datetime = Field(alias="startedAt")
    completed_at: datetime | None = Field(alias="completedAt")
    #: Prose, for the screen. Null unless the run failed.
    failure_reason: str | None = Field(alias="failureReason")
    #: Raw, for reporting. Whatever the driver or the provider said - this is
    #: what "failureReason" used to carry, and it was never prose.
    error: str | None = None
    #: What a teacher quotes for a failed run, and what finds it in the log.
    incident_id: str | None = Field(default=None, alias="incidentId")
    #: Which kind of failure, so the screen can choose its own words instead
    #: of only echoing failureReason. Carries safety_held_at_source when the
    #: first check refused the teacher's own file, and safety_held when a
    #: later check refused Nevo's generated content, which is what lets "Try
    #: that again" say a safety check held it rather than showing a generic
    #: failure. Null unless the
    #: run failed. It never says which rule fired or what matched it.
    reason_code: str | None = Field(default=None, alias="reasonCode")
    review_notes: list[dict[str, object]] = Field(alias="reviewNotes")
    segment_count: int = Field(alias="segmentCount")
    #: Segments the AI contributed nothing to. Equal to segmentCount means the
    #: lesson is deterministic fallback text and is worth regenerating.
    fallback_segment_count: int = Field(alias="fallbackSegmentCount")

    @classmethod
    def from_state(cls, state: ParseRunState) -> "ParseRunResponse":
        return cls(
            parseRunId=state.parse_run_id,
            lessonId=state.lesson_id,
            status=state.status,
            finished=state.status
            in {
                ContentParseStatus.COMPLETED,
                ContentParseStatus.COMPLETED_WITH_REVIEW,
                ContentParseStatus.FAILED,
            },
            startedAt=state.started_at,
            completedAt=state.completed_at,
            failureReason=state.failure_reason,
            error=state.error,
            incidentId=state.incident_id,
            reasonCode=(
                failure_code(state.error or state.failure_reason or "")
                if state.status is ContentParseStatus.FAILED
                else None
            ),
            reviewNotes=list(state.review_notes),
            segmentCount=state.segment_count,
            fallbackSegmentCount=state.fallback_segment_count,
        )


@router.post(
    "/parse",
    response_model=ParseAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={403: {"description": "Role is not permitted to parse content"}},
)
async def parse_content(
    payload: ParseContentRequest,
    principal: PrincipalDependency,
    service: ContentParsingDependency,
) -> ParseAcceptedResponse:
    """Start a parse. Poll ``pollUrl`` until it reports finished."""
    lesson_id, parse_run_id = await service.start(
        request=ContentParseRequest(
            title=payload.title,
            source_type=payload.source_type,
            source_text=payload.source_text,
            pages=tuple(
                SourcePage(page_number=page.page_number, text=page.text) for page in payload.pages
            ),
            source_metadata=payload.source_metadata,
        ),
        requested_by_user_id=principal.user_id,
    )
    return ParseAcceptedResponse.started(lesson_id=lesson_id, parse_run_id=parse_run_id)


@router.post(
    "/lessons/{lesson_id}/regenerate",
    response_model=ParseAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {"description": "Role is not permitted; teacher or admin only"},
        404: {"description": "Lesson not found in this school"},
        409: {"description": "Lesson has no stored content to regenerate"},
    },
)
async def regenerate_lesson(
    lesson_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: ContentParsingDependency,
) -> ParseAcceptedResponse:
    """Rebuild a lesson in place. Poll ``pollUrl`` until it reports finished.

    Regeneration re-parses the lesson's own stored segment text, so it does
    not need the original upload and works on a lesson that was seeded
    directly.
    """
    actor = await require_school_actor(
        session,
        principal,
        roles={"teacher", "senco_admin", "other_admin"},
    )
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None or lesson.school_id != actor.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    segments = list(
        await session.scalars(
            select(LessonSegment)
            .where(LessonSegment.lesson_id == lesson_id)
            .order_by(LessonSegment.sequence_order)
        )
    )
    source_text = "\n\n".join(segment.body.strip() for segment in segments if segment.body.strip())
    if not source_text:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "lesson_source_unavailable",
                "message": "This lesson has no stored content to regenerate.",
            },
        )
    metadata = dict(lesson.source_reference or {})
    if lesson.subject:
        metadata["subject"] = lesson.subject
    lesson_id_started, parse_run_id = await service.start(
        request=ContentParseRequest(
            title=lesson.title,
            source_type=lesson.source_type,
            source_text=source_text,
            source_metadata=metadata,
        ),
        requested_by_user_id=principal.user_id,
        existing_lesson_id=lesson.id,
    )
    return ParseAcceptedResponse.started(
        lesson_id=lesson_id_started,
        parse_run_id=parse_run_id,
    )


@router.get(
    "/parse-runs/{parse_run_id}",
    response_model=ParseRunResponse,
    responses={404: {"description": "Parse run not found in this school"}},
)
async def read_parse_run(
    parse_run_id: UUID,
    principal: PrincipalDependency,
    session: DatabaseSession,
    service: ContentParsingDependency,
) -> ParseRunResponse:
    """How a client observes a parse finishing.

    The run id was previously returned by the parse endpoints and accepted by
    nothing, so there was no way to find out whether the work had completed.
    """
    actor = await require_school_actor(
        session,
        principal,
        roles={"teacher", "senco_admin", "other_admin"},
    )
    state = await service.run_state(parse_run_id)
    if state is None or state.school_id != actor.school_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parse run not found")
    return ParseRunResponse.from_state(state)


@router.post(
    "/media/url",
    response_model=MediaUrlResponse,
    dependencies=[Depends(require_learning_consent_if_student)],
    responses={
        400: {"description": "invalid_storage_path"},
        502: {"description": "storage_unavailable"},
        404: {"description": "Media is not available to this account or is awaiting approval"},
    },
)
async def refresh_media_url(
    payload: MediaUrlRequest,
    principal: PrincipalDependency,
    service: LessonMediaDependency,
    session: DatabaseSession,
) -> MediaUrlResponse:
    """Re-issue a playable URL for stored lesson audio or imagery.

    Public buckets return the stable public URL. Private buckets return a fresh
    signed URL, which is how a lesson parsed before the last expiry stays
    playable.
    """
    try:
        path = service._validate(payload.storage_path)
        lookup_path = (
            path.removesuffix("-preview.webp") + ".webp" if path.endswith("-preview.webp") else path
        )
        from nevo.api.product_learning import _lesson_for_actor
        from nevo.intelligence.learner_scope import review_gate_applies

        matches = list(
            await session.scalars(
                select(LessonSegment).where(
                    or_(
                        LessonSegment.visual_variant["storagePath"].astext == lookup_path,
                        LessonSegment.audio_variant["storagePath"].astext == lookup_path,
                        LessonSegment.calculation_variant["steps"].contains(
                            [{"narrationAudio": {"storagePath": lookup_path}}]
                        ),
                    )
                )
            )
        )
        permitted = False
        for segment in matches:
            try:
                actor, _ = await _lesson_for_actor(segment.lesson_id, principal, session)
            except HTTPException as error:
                if error.status_code in {403, 404, 409}:
                    continue
                raise
            if actor.role == "student":
                if (
                    review_gate_applies(actor)
                    and segment.needs_review
                    and segment.approved_at is None
                ):
                    continue
                if (
                    path.startswith("images/")
                    and (segment.visual_variant or {}).get("safetyPolicyVersion") != POLICY_VERSION
                ):
                    continue
            permitted = True
            break
        if not permitted and principal.role in {"teacher", "senco_admin", "other_admin"}:
            actor = await require_school_actor(session, principal)
            pending = await session.scalar(
                select(DeferredLessonMedia.id)
                .join(
                    Lesson,
                    Lesson.id == DeferredLessonMedia.lesson_id,
                )
                .where(
                    Lesson.school_id == actor.school_id,
                    DeferredLessonMedia.status.in_(["awaiting_review", "approved"]),
                    DeferredLessonMedia.result["safetyPolicyVersion"].astext == POLICY_VERSION,
                    or_(
                        DeferredLessonMedia.result["image"]["storagePath"].astext == lookup_path,
                        DeferredLessonMedia.result["audio"]["storagePath"].astext == lookup_path,
                        DeferredLessonMedia.result["stepNarrations"].contains(
                            [{"audio": {"storagePath": lookup_path}}]
                        ),
                    ),
                )
                .limit(1)
            )
            permitted = pending is not None
        if not permitted:
            raise HTTPException(404, detail={"code": "media_not_available"})
        url, expires_in_seconds = await service.url_for(payload.storage_path)
    except InvalidMediaPathError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_storage_path", "message": str(error)},
        ) from error
    except StorageError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "storage_unavailable", "message": str(error)},
        ) from error
    return MediaUrlResponse(
        storage_path=payload.storage_path,
        url=url,
        expires_in_seconds=expires_in_seconds,
    )

from datetime import date, datetime
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    computed_field,
    field_validator,
    model_serializer,
    model_validator,
)

from nevo.api.auth import SessionResponse
from nevo.api.lesson_contracts import (
    AudioVariant,
    CalculationVariant,
    CheckpointOption,
    ComprehensionCheckpoint,
    DepthVariants,
    InteractiveVariant,
    ReadingChunk,
    ReadingGroup,
    TextVariant,
    VisualVariant,
    segment_modalities,
)
from nevo.content_parsing.descriptions import clean_lesson_description
from nevo.content_parsing.failures import UploadReasonCode
from nevo.content_parsing.media_contracts import MediaPreparation
from nevo.content_parsing.numerals import NumeralResponse, numeral_payloads
from nevo.domain.accounts.age_bands import AgeBand
from nevo.domain.accounts.vocabulary import (
    AuthMethod,
    ClassSource,
    ConsentStatus,
    InvitationDeliveryStatus,
    NotificationCategory,
    UserRole,
    UserStatus,
)
from nevo.domain.ask_nevo.vocabulary import AskNevoQuestionCategory
from nevo.domain.attention_flags.vocabulary import AttentionFlagType
from nevo.domain.consent.vocabulary import ParentRightType
from nevo.domain.intelligence.vocabulary import (
    AccommodationType,
    AssignmentStatus,
    ClassInsightState,
    ContentParseStatus,
    LessonContentType,
    LessonSourceType,
    ScaffoldingLevel,
    SegmentReviewReason,
    UploadStage,
    UploadStatus,
)
from nevo.domain.signal_events.vocabulary import LessonCompletionStatus
from nevo.intelligence.comprehension import (
    ComprehensionGate,
    ComprehensionPolicy,
    ReteachingResponse,
)
from nevo.intelligence.delivery_preferences import LessonChoice, SegmentChoice, SegmentFormatChoice


def _camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.title() for part in tail)


class CamelResponse(BaseModel):
    model_config = ConfigDict(alias_generator=_camel, populate_by_name=True)


def _sent_only_when_set() -> Any:
    """A field that is in the schema but left out of the body when None.

    For the fields a /me response gains after its model (ME-K4): documented
    here so the app's contract check sees them, without a school response
    gaining a key of nulls it never had.
    """

    return Field(default=None, exclude_if=lambda value: value is None)


class SafetyPassage(CamelResponse):
    """A passage the safety check flagged or refused, on a /me learner's own lesson."""

    pages: list[int]
    category: str | None = None
    #: Lydia's message for the learner, on a refused passage where her ruling has one.
    message: str | None = _sent_only_when_set()


class HeldSection(CamelResponse):
    """Where a section held for safety was. It never reaches the learner (ME-K27)."""

    #: The visible section it came after; null when it was the first.
    after_segment_id: UUID | None
    message: str | None = _sent_only_when_set()


class AttemptCalibration(CamelResponse):
    """A /me learner's prediction against what this check showed (ruling D1)."""

    predicted: str
    reached: str | None = _sent_only_when_set()
    gap: str | None = _sent_only_when_set()


class OwnLessonProgress(CamelResponse):
    """A /me learner's progress on one of their own lessons (ME-K18)."""

    status: Literal["not_started", "in_progress", "completed"]
    completed_at: datetime | None = None
    #: ME-K34: the section the learner is on, zero-based, as the school's
    #: progress rows have it. Only while in_progress; null otherwise.
    segment_position: int | None = None


class LibraryTotalsResponse(CamelResponse):
    lessons_uploaded: int
    live_to_classes: int
    in_review: int


class UploadReasonCatalogueResponse(CamelResponse):
    codes: list[UploadReasonCode]
    fallback_code: Literal["unknown"] = "unknown"


class HelpCategoryCatalogueResponse(CamelResponse):
    codes: list[AskNevoQuestionCategory]
    fallback_code: Literal["general"] = "general"


class PulseBandResponse(CamelResponse):
    code: Literal["support", "mixed", "steady"]
    minimum_inclusive: float
    maximum: float
    maximum_inclusive: bool
    label: str


class PulseThresholdsResponse(CamelResponse):
    score_minimum: Literal[0] = 0
    score_maximum: Literal[100] = 100
    bands: list[PulseBandResponse]
    no_data_label: str


def renderable_review_reasons(value: object) -> object:
    """Never fail a whole lesson over a reason we cannot name.

    Rows written before the parse filtered these can hold free text the model
    wrote in its own words, and one such sentence made every read of that
    lesson a 500. The lesson is what the teacher came for; a reason the
    console has no copy for is not worth losing it over.
    """

    if not isinstance(value, list):
        return value
    known = {reason.value for reason in SegmentReviewReason}
    return [reason for reason in value if reason in known]


#: Three, and deliberately. Billing issues one invoice per term start, so a
#: fourth date is a fourth invoice a school never agreed to.
MAX_TERM_START_DATES = 3


class AcademicConfig(CamelResponse):
    """A school's own academic calendar.

    Only the field the backend actually reads is named. Anything else a
    school has stored is passed through untouched rather than dropped,
    because typing this shape is meant to tell a client what Nevo uses, not
    to decide what a school may keep.
    """

    model_config = ConfigDict(alias_generator=_camel, populate_by_name=True, extra="allow")

    #: When each term begins, in the school's own calendar. Per-term billing
    #: invoices from these dates; with none stored the contract year is split
    #: into three equal spans instead, which is a guess at somebody's term.
    term_start_dates: list[date] = Field(
        default_factory=list,
        # Three, and deliberately. Billing issues one invoice per term start,
        # so a fourth date is a fourth invoice: raising this cap would bill a
        # school four times a year, quietly. If a school's calendar really
        # has four terms that is a pricing decision before it is a validation
        # one, so it stays refused rather than silently charged.
        # Not max_length: that constraint fires first and reports "List should
        # have at most 3 items", which tells a school nothing about invoices.
        # The schema still says three; the validator below says why.
        json_schema_extra={"maxItems": MAX_TERM_START_DATES},
        description=(
            "Term start dates as ISO dates, earliest first. Nigerian schools "
            "run three terms, so send three; fewer means Nevo falls back to "
            "splitting the contract year evenly."
        ),
        examples=[["2026-09-14", "2027-01-11", "2027-04-19"]],
    )

    #: The school year new classes are filed under when none is sent, e.g.
    #: "2026/2027". Null means Nevo works it out from today's date. L75.
    current_academic_session: str | None = Field(
        default=None,
        pattern=r"^\d{4}/\d{4}$",
        description=(
            "The academic year new classes default to, as YYYY/YYYY with "
            "consecutive years. Null to let Nevo work it out from the date."
        ),
        examples=["2026/2027"],
    )

    @field_validator("current_academic_session")
    @classmethod
    def _consecutive_years(cls, value: str | None) -> str | None:
        if value is None:
            return value
        first, second = (int(part) for part in value.split("/"))
        if second != first + 1:
            raise ValueError("An academic year runs from one year into the next, e.g. 2026/2027.")
        return value

    @field_validator("term_start_dates")
    @classmethod
    def _three_terms_at_most(cls, value: list[date]) -> list[date]:
        """Refuse a fourth date rather than quietly keeping the first three.

        Dropping one would be the worst of the three options: the school sees
        its calendar accepted, and then gets invoiced on a year it did not
        configure. So it is refused, in words that say what to do about it.
        """

        if len(value) > MAX_TERM_START_DATES:
            raise ValueError(
                "A school year here runs three terms, and billing issues one "
                f"invoice per term start, so at most {MAX_TERM_START_DATES} "
                f"dates can be stored - {len(value)} were sent. Send the three "
                "term starts; a four-term calendar is a pricing change first."
            )
        return value


class SchoolResponse(CamelResponse):
    id: UUID
    name: str
    code: str | None
    slug: str | None
    profile: dict[str, object]
    academic_config: AcademicConfig
    retention_policy: str
    retention_days: int
    school_type: str | None = None
    founding_partner: bool = False
    admin_seat_limit: int = 5
    #: When this record last changed. T19, 19 November.
    updated_at: datetime | None = None
    #: The school's own logo (S102, AO-229): a public image URL, or null when
    #: none is set. Set with PUT /api/v1/school/logo.
    logo_url: str | None = None


class SchoolRosterCounts(CamelResponse):
    """Who is on the roster, in numbers a screen can be built on.

    Previously an untyped dict, so nothing here was discoverable from the
    schema and a caller had to know the keys by hearsay.

    Students are split by status deliberately. A plan-cost estimate multiplies
    a headcount by a rate, and whether a student who was invited but has never
    signed in should be billed is a commercial decision, not one this endpoint
    should quietly make by folding them into a single total.
    """

    active_students: int = 0
    invited_students: int = 0
    teachers: int = 0
    senco_admins: int = 0
    other_admins: int = 0
    classes: int = 0

    @property
    def enrolled_students(self) -> int:
        """Every student on the roster, however they got there."""
        return self.active_students + self.invited_students


class SchoolOverviewResponse(CamelResponse):
    school_id: UUID
    counts: SchoolRosterCounts
    period: Literal["current"] = "current"
    class_activity: list["ClassActivityRecency"] = Field(default_factory=list)
    #: S98 (AO-042): children who opened a lesson since Monday, once each.
    active_this_week: int = 0
    #: "Term 2, 2026/2027" from the school's term dates, or null.
    term_label: str | None = None
    #: Where the date sits against the school's half-term breaks, or null
    #: when it set none.
    half_term: Literal["before_half_term", "half_term_break", "after_half_term"] | None = None


class ClassActivityRecency(CamelResponse):
    class_id: UUID
    class_name: str
    last_activity_at: datetime | None


class ClassTeacherResponse(CamelResponse):
    """One teacher who holds a class, named.

    The class list is built around showing who teaches each class, and the
    count alone meant a request per class to find out who they were.
    """

    id: UUID
    name: str
    role: UserRole


class ClassSummaryResponse(CamelResponse):
    id: UUID
    name: str
    code: str | None
    year_group: str | None
    #: "A" of "JSS 2A", where the school's name carries one.
    section: str | None = None
    #: Which school year this class is. Two JSS 1As a year apart are two
    #: classes, and the console has to be able to say which is which.
    academic_session: str | None = None
    #: Which term the school is in now, named the way the school names it.
    #: Derived from the school's own term start dates rather than stored, so
    #: there is nothing to keep in step. Null where a school has not
    #: configured them: naming a term we guessed at would be worse than
    #: naming none. T11, 20 November.
    term: str | None = None
    capacity: int | None = None
    source: ClassSource | None = None
    subjects: list[str] = Field(default_factory=list)
    student_count: int
    #: How many teachers hold the class. A class with none is the "No teacher
    #: yet" state the console draws, and it was counting that from a separate
    #: request per class.
    teacher_count: int = 0
    #: Who they are, not just how many. Same single query as the count, so
    #: the list still costs one query for the page rather than one per class.
    teachers: list[ClassTeacherResponse] = Field(default_factory=list)
    archived_at: datetime | None


class ClassOptionResponse(CamelResponse):
    id: UUID
    name: str
    year_group: str | None


class IdCodeResponse(CamelResponse):
    id: UUID
    code: str | None


class IdNameResponse(CamelResponse):
    id: UUID
    name: str


class TeacherSummaryResponse(CamelResponse):
    id: UUID
    name: str
    #: S59: the parts of name, so the app can greet or sort without splitting
    #: a full name itself (which goes wrong on "Mary Ann Okafor").
    first_name: str | None = None
    last_name: str | None = None
    email: str | None
    status: UserStatus
    class_count: int = 0
    #: The classes this teacher holds, by name.
    #:
    #: classCount said how many and never which, so a roster could show "3"
    #: against a name and leave an admin opening each teacher in turn to find
    #: out who covers JSS 2B. The names are already joined for the count, so
    #: this costs one grouped query for the page rather than one per teacher -
    #: which at ~280ms a round trip is the whole difference. T14, 20 November.
    teaches: list[str] = Field(default_factory=list)
    #: The subjects this teacher teaches, by display name - what the admin's
    #: Teachers list shows in its Teaches column. teaches stays the classes.
    #: S7, 25 November.
    subjects: list[str] = Field(default_factory=list)
    last_active_at: datetime | None = None
    learning_support: bool = False
    learning_support_granted_at: datetime | None = None
    learning_support_granted_by: UUID | None = None
    learning_support_granted_by_name: str | None = None


class TeacherDetailResponse(TeacherSummaryResponse):
    class_ids: list[UUID]


class StudentConsentSummaryResponse(CamelResponse):
    status: ConsentStatus
    actor_id: UUID | None = None
    actor_name: str | None = None
    timestamp: datetime | None = None
    channel: str | None = None
    #: Pending requests only (S67): the guardian the request went to. actorName
    #: is whoever sent it.
    recipient_name: str | None = None
    recipient_parent_link_id: UUID | None = None


class StudentSummaryResponse(CamelResponse):
    id: UUID
    name: str
    login_identifier: str | None
    admission_number: str | None
    status: UserStatus
    #: A closed set, derived from the date of birth. Free text until now, and
    #: in practice the string form of an age, which nothing could match.
    #: SCRUM-175, and ask B5.
    age_band: AgeBand | None
    consent: StudentConsentSummaryResponse
    #: Each guardian linked to the child, by name (L48, S19). The name the
    #: parent gave at account setup once they have one, otherwise the name
    #: the school entered. A guardian with no name on either is left out.
    guardian_names: list[str] = Field(default_factory=list)
    #: Drawn instead of initials on the roster and the teacher's lists.
    #: SCRUM-314 moved the shape and colourway onto the child, so a teacher
    #: sees the same avatar the child sees on any tablet.
    avatar_tone: str | None = None
    avatar_shape: str | None = None
    avatar_colourway: str | None = None
    profile_image_url: str | None = None


class StudentGuardianResponse(CamelResponse):
    """One guardian on a child's record. S31."""

    parent_link_id: UUID
    name: str | None
    #: As the guardian gave it (mother, father, guardian...); null if unknown.
    relationship: str | None = None
    #: The guardian the school entered with the child: its contact.
    primary_contact: bool
    account_created: bool
    #: Their most recent signed-in activity; null if they never signed in.
    last_active_at: datetime | None = None
    #: S102 (AO-075): whether this guardian gave the consent learning needs,
    #: and the staff member who added them (null before 13 Dec 2026).
    consented: bool = False
    added_by_user_id: UUID | None = None
    added_by_name: str | None = None
    #: S155: whether this guardian can sign in today (an active account, not
    #: an invited stub). Say "account active" only when this is true.
    account_active: bool = False


class StudentClassPlacementResponse(CamelResponse):
    """A class the child is in, and since when (S102, AO-070).

    A move replaces the enrolment, so joinedAt is the date of the last move
    into this class, or the enrolment date if they never moved.
    """

    class_id: UUID
    class_name: str
    joined_at: datetime | None


class ScheduledMoveResponse(CamelResponse):
    """S135: a class move waiting for its day."""

    id: UUID
    to_class_id: UUID
    to_class_name: str
    effective_on: date
    scheduled_at: datetime


class StudentDetailResponse(CamelResponse):
    id: UUID
    #: When the child's account was made: their enrolment date.
    enrolled_at: datetime | None = None
    #: Who added them, where an administrator did. Null before 1 Dec 2026.
    added_by_user_id: UUID | None = None
    added_by_name: str | None = None
    #: When the school removed the child (ended the purpose, or erased);
    #: null for a child who is on the roster or only paused.
    removed_at: datetime | None = None
    guardians: list[StudentGuardianResponse] = Field(default_factory=list)
    date_of_birth: date | None = None
    first_name: str | None
    last_name: str | None
    login_identifier: str | None
    admission_number: str | None
    email: str | None
    status: UserStatus
    age_band: AgeBand | None
    class_ids: list[UUID]
    first_use: bool
    consent: StudentConsentSummaryResponse
    #: S127: for a removed child, the date their data is deleted. Restoring
    #: works until then. Null for a child on the roster. retentionDays is the
    #: school's own period, at most 180, for every child.
    deletion_due_at: datetime | None = None
    retention_days: int | None = None
    #: S102 (AO-072): when the account was deactivated; removedAt is when
    #: the school ended its purpose, which is not the same thing.
    deactivated_at: datetime | None = None
    #: S154: whether the child's lessons open (active, learning consent
    #: confirmed), the same as the parent read's lessonsOpen.
    lessons_open: bool = False
    #: S135: a move into another class on a later day; null if none waits.
    scheduled_move: ScheduledMoveResponse | None = None
    #: S102 (AO-073): for a child on the roster, the date their data would be
    #: deleted if removed today, so it can be shown before confirming.
    deletion_due_if_removed_today: datetime | None = None
    #: S102 (AO-070): each class with the date the child joined it.
    classes: list[StudentClassPlacementResponse] = Field(default_factory=list)


class StudentEnrollmentResponse(CamelResponse):
    id: UUID
    login_identifier: str
    #: Whether the parent's consent request went out as part of adding the
    #: child. False when no parent email was given, or when sending failed -
    #: the child is still enrolled either way, so the screen has to be able
    #: to say "this one still needs asking" rather than leaving an admin to
    #: assume it was done. Nothing starts the removal countdown until the
    #: request exists, so an unsent one is a child who is billed and can
    #: never start.
    consent_requested: bool = False


class StudentMoveResponse(CamelResponse):
    student_id: UUID
    class_id: UUID
    #: S135: the day the move happens when it was dated later; null when
    #: the child moved now.
    scheduled_for: date | None = None


class PinClearedResponse(CamelResponse):
    """A child's PIN was cleared. Nobody was told what it used to be.

    This used to generate a four-digit PIN and return it, so an adult both
    chose a child's credential and knew it. SCRUM-216 settles that nobody
    except the child ever sets a PIN, and an adult already linked to the child
    can only clear one: a reset needs proof the person asking owns the
    account, and nothing available to a child supplies that - no email, no
    phone, and every enrolment fact is known to the children sitting beside
    them. So any self-service reset is also a route into a classmate's
    account, and a child signed in as a classmate teaches the engine from
    somebody else's behaviour.

    The teacher is not choosing a credential. They are answering the one
    question a machine cannot answer about a child with no email: whether
    this is really her.
    """

    student_id: UUID
    cleared_at: datetime
    #: True always, and stated rather than implied: the child sets their own
    #: PIN at their next sign-in and cannot reach a lesson before they do.
    child_sets_next: bool = True
    #: How many digits the child will be asked for, so the length travels with
    #: the PIN rather than being hardcoded in each screen. SCRUM-179.
    pin_length: Literal[4] = 4
    #: Repeating a clear is an idempotent success. No second audit event is
    #: written and the original clear window remains in place.
    already_cleared: bool = False


class NotificationPreferenceResponse(CamelResponse):
    category: NotificationCategory
    in_app: bool
    email: bool


class PersonalSettingsResponse(CamelResponse):
    user_id: UUID
    preferences: dict[str, object]


class OpsFeedbackResponse(CamelResponse):
    id: UUID
    account_ref: str
    role: UserRole
    type: str
    note: str
    context: str
    status: str
    created_at: datetime


class OpsOverviewResponse(CamelResponse):
    schools: int
    active_users: int
    lesson_sessions: int
    raw_touch_signals_exposed: Literal[0]


class SchoolCodeResponse(CamelResponse):
    school_id: UUID
    school_name: str
    slug: str
    auth_method: AuthMethod
    classes: list[ClassOptionResponse]
    #: S98 (AO-021): google or microsoft when the school signs in that way.
    sso_provider: str | None = None
    #: S98: the school's town and state, from its billing address, or null.
    place: str | None = None


class AuthSessionRecordResponse(CamelResponse):
    id: UUID
    current: bool
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    active: bool
    #: T18: "iPhone", "Mac", "Android phone"... null when not recognised or
    #: for a session from before 1 December.
    device: str | None = None
    #: T18: "Safari", "Chrome", "Edge"... null likewise.
    browser: str | None = None


class InvitedClassResponse(CamelResponse):
    class_id: UUID
    class_name: str | None = None
    subject_id: UUID
    subject_name: str | None = None


class InvitationResponse(CamelResponse):
    id: UUID
    token: str | None = None
    role: str | None = None
    email: str | None = None
    name: str | None = None
    status: Literal["pending", "joined", "accepted", "revoked", "expired", "conflicted"] | None = (
        None
    )
    class_id: UUID | None = None
    #: The classes this invitation will attach on acceptance, each with the
    #: subject the teacher takes to it. Empty for a student, and for a
    #: teacher invitation written before this existed - those carry the
    #: single classId above, which is recorded and not applied. T15.
    classes: list["InvitedClassResponse"] = Field(default_factory=list)
    created_at: datetime | None = None
    expires_at: datetime
    delivery_status: InvitationDeliveryStatus | None = None
    consent_status: ConsentStatus | None = None


class RejectedInvitationResponse(CamelResponse):
    row: int
    reason: str
    code: str | None = None
    value: str | None = None


class BulkInvitationResponse(CamelResponse):
    created: list[InvitationResponse]
    rejected: list[RejectedInvitationResponse]
    row_number_base: Literal[1] = 1


class JoinInspectionResponse(CamelResponse):
    status: Literal["valid"]
    role: UserRole
    school_name: str | None
    expires_at: datetime
    #: Who the invitation was addressed to, so the screen can greet them
    #: rather than ask a child to type a name the link already knows. Null
    #: where the school did not supply one - the roster import asks for names
    #: without insisting on them.
    first_name: str | None = None
    last_name: str | None = None


class JoinAcceptedResponse(CamelResponse):
    user_id: UUID
    role: UserRole
    login_identifier: str | None
    consent_status: ConsentStatus | None = None
    #: The account was just created by somebody holding a valid one-time
    #: token, which is the same authorisation the class-code path signs a
    #: child in on. Without it a child who arrived by invite link finishes
    #: onboarding signed out, with no school code to sign back in with, and
    #: whatever they did during onboarding has nowhere to be submitted.
    session: SessionResponse | None = None


class ParentRightResponse(CamelResponse):
    request_id: UUID
    request_type: ParentRightType
    status: str
    reason_recorded: bool


class LessonSummaryResponse(CamelResponse):
    #: /me only: the learner's own progress on the lesson.
    progress: OwnLessonProgress | None = _sent_only_when_set()
    can_assign: bool = False
    id: UUID
    title: str
    description: str | None = None
    status: ContentParseStatus
    source_type: LessonSourceType
    segment_count: int
    review_segment_count: int
    subject: str | None = None
    assignment_count: int = 0
    review_complete: bool = False
    can_assign: bool = False
    #: Sum of the lesson's segment estimates, so a list view can show a
    #: duration without fetching every segment.
    estimated_minutes: int = 0
    #: Which classes this lesson is assigned to, by name.
    #:
    #: A list view showed a lesson's assignment count and not who it was
    #: assigned to, so a teacher scanning the page could see "3" and not
    #: which three. Taken from the live assignments in one grouped query for
    #: the whole page: at ~280ms a round trip, a per-lesson lookup here would
    #: have cost a second on a four-lesson page. T11, 20 November.
    class_names: list[str] = Field(default_factory=list)
    #: Who wrote the lesson. Without it a client cannot tell its own teacher's
    #: work from the rest of the school's, even after fetching the list.
    created_by_id: UUID | None = None
    created_by_name: str | None = None
    #: How many sections a teacher has still not cleared.
    #:
    #: ``reviewSegmentCount`` counts what was ever flagged and does not fall as
    #: sections are approved, which is correct but is not what a library card
    #: needs - a lesson already read by seven children was still saying "Needs
    #: review". This is the number that reaches zero, the same one the
    #: assignment refusal reports as unapprovedSegmentCount.
    unapproved_segment_count: int = 0
    #: Why this one could not be prepared, in words a teacher can read. Null
    #: unless status is failed, and never the driver's own text.
    failure_reason: str | None = None
    #: What a teacher quotes for it.
    incident_id: str | None = None
    created_at: datetime

    _content_description = field_validator("description", mode="before")(clean_lesson_description)


class ActivityAvailability(CamelResponse):
    """Teacher-only reason an authored activity is currently withheld."""

    reachable_by_students: Literal[False]
    reason: Literal["safety_instruction_not_rendered"]


class ClassPractical(CamelResponse):
    suitable: bool
    materials: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    safety: str | None = None
    approved_by: UUID
    approved_at: datetime


def co_construction_chunk(chunks: list[tuple[str, str]], statements: list[str]) -> str | None:
    """The chunk after which co-construction starts (S87).

    The first chunk that states the calculation, compared without spaces or
    case; otherwise the last chunk; None for a part with no chunks.
    """

    def squash(text: str) -> str:
        return "".join(text.split()).casefold()

    wanted = [squash(text) for text in statements if text and squash(text)]
    for chunk_id, text in chunks:
        if any(item in squash(text) for item in wanted):
            return chunk_id
    return chunks[-1][0] if chunks else None


class LessonSegmentResponse(CamelResponse):
    #: /me only, and only when true: the safety check flagged this section
    #: and it was released to the learner (ruling A).
    safety_flagged: bool | None = _sent_only_when_set()
    id: UUID
    segment_key: str
    sequence_order: int
    content_type: LessonContentType
    title: str | None
    body: str
    reading_chunks: list[ReadingChunk] = Field(default_factory=list)

    #: The numbers in body, for numerical support (S47). Derived.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def numerals(self) -> list[NumeralResponse]:
        return numeral_payloads(self.body)

    #: Which mechanism teaches this block, as the engine chose it when the
    #: lesson was prepared (the same rule nevo.harness.trace.mechanism
    #: records): co_construction for a worked calculation the child builds
    #: step by step, interactive for an activity, explanation otherwise. The
    #: player enters its co-construction state on co_construction. S35.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def mechanism(self) -> Literal["co_construction", "interactive", "explanation"]:
        from nevo.harness.trace import block_mechanism

        return cast(
            Literal["co_construction", "interactive", "explanation"],
            block_mechanism(self.calculation_variant, self.interactive_variant),
        )

    #: S87: where in this part the player enters co-construction. chunkId is
    #: the reading chunk to read up to and including (the first that states
    #: the calculation, else the last, so the worked steps follow the
    #: reading); stepId is the step to start on. The chunks after chunkId are
    #: read once the steps finish. Null unless mechanism is co_construction.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def co_construction_entry(self) -> dict[str, str | None] | None:
        if self.mechanism != "co_construction" or self.calculation_variant is None:
            return None
        steps = self.calculation_variant.steps
        return {
            "chunkId": co_construction_chunk(
                [(chunk.id, chunk.text) for chunk in self.reading_chunks],
                [self.calculation_variant.expression, self.calculation_variant.full_equation],
            ),
            "stepId": steps[0].step_id if steps else None,
        }

    reading_groups: list[ReadingGroup] = Field(default_factory=list)
    #: Which concept this segment teaches. SCRUM-177, ask B25.
    concept_id: UUID | None = None
    available_modalities: list[str]
    available_formats: list[Literal["text", "audio", "visual", "interactive"]] = Field(
        default_factory=list
    )
    recommended_format: Literal["text", "audio", "visual", "interactive"] | None = None
    delivery_preference: SegmentChoice | None = None
    primary_modality: Literal["text", "visual", "audio", "interactive"] | None = None

    @model_validator(mode="before")
    @classmethod
    def authored_delivery(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            modes = segment_modalities(
                value.get("contentType", value.get("content_type")),
                value.get("availableModalities", value.get("available_modalities", [])),
                value.get("calculationVariant", value.get("calculation_variant")),
            )
            value["availableModalities"] = modes
            selected = value.get("primaryModality", value.get("primary_modality"))
            value["primaryModality"] = (
                selected if selected in modes else modes[0] if modes else None
            )
        return value

    comprehension_checkpoints: list[ComprehensionCheckpoint]
    text_variant: TextVariant | None = None
    visual_variant: VisualVariant | None = None
    audio_variant: AudioVariant | None = None
    interactive_variant: InteractiveVariant | None = None
    class_practical: ClassPractical | None = None
    activity_availability: "ActivityAvailability | None" = None
    class_practical: ClassPractical | None = None
    calculation_variant: CalculationVariant | None = None
    #: The simpler and the longer version of ``body``. The adaptation plan's
    #: ``simplify`` and ``expand`` actions read from here; null means fall
    #: back to ``body``.
    depth_variants: DepthVariants | None = None
    needs_review: bool = False
    review_reasons: list[SegmentReviewReason] = Field(default_factory=list)
    #: Whether a teacher has cleared these variants for children to see.
    #: A lesson with any segment unapproved cannot be assigned.
    approved: bool = True
    approved_at: datetime | None = None
    #: Estimated time to work through this segment, for the review screen's
    #: per-segment and total minute figures.
    estimated_minutes: int = 0

    @model_serializer(mode="wrap")
    def omit_clear_activity_status(self, handler):
        result = handler(self)
        if self.activity_availability is None and isinstance(result, dict):
            result.pop("activityAvailability", None)
            result.pop("activity_availability", None)
        return result

    _keep_renderable = field_validator("review_reasons", mode="before")(renderable_review_reasons)

    @field_validator("visual_variant", mode="before")
    @classmethod
    def only_deliverable_images(cls, value: object) -> object:
        if isinstance(value, dict):
            try:
                return VisualVariant.model_validate(value)
            except ValidationError:
                # A proposed diagram is not a generated bitmap. Calculations
                # render their own scaffold without an image variant.
                return None
        return value


class LessonModuleResponse(CamelResponse):
    id: UUID
    title: str
    recap: str | None
    preview: str | None
    sequence_order: int
    segment_ids: list[str]
    #: UUIDs for the same ordered sections; segmentIds remains the legacy key list.
    segment_record_ids: list[UUID] = Field(default_factory=list)
    segments: list[LessonSegmentResponse] = Field(default_factory=list)


class LessonClassResponse(CamelResponse):
    """One class a lesson was assigned to."""

    id: UUID
    name: str
    year_group: str | None = None
    #: How many children in this class hold it, which is what the screen
    #: counts rather than the raw assignment rows.
    student_count: int = 0


class LessonDetailResponse(LessonSummaryResponse):
    #: /me only, each only when there is one: what the safety check did.
    flagged_passages: list[SafetyPassage] | None = _sent_only_when_set()
    refused_passages: list[SafetyPassage] | None = _sent_only_when_set()
    held_sections: list[HeldSection] | None = _sent_only_when_set()
    confirmation_summary: str | None
    #: Written for the child. confirmationSummary is the parser talking to a
    #: teacher about its own confidence; this is what a learner reads when the
    #: lesson ends.
    recap: str | None = None
    #: Questions to close on, in the same shape as a segment checkpoint so one
    #: renderer serves both.
    assessment: list[ComprehensionCheckpoint] = Field(default_factory=list)

    segments: list[LessonSegmentResponse]
    modules: list[LessonModuleResponse]
    #: Every class this lesson reached, not one of them. The detail screen
    #: shows them all, and assignmentCount is a number - so the alternative
    #: was a request per class across the teacher's own list, filtered to
    #: those with somebody assigned.
    classes: list[LessonClassResponse] = Field(default_factory=list)

    @model_validator(mode="after")
    def attach_module_segments(self):
        by_key = {}
        for segment in self.segments:
            by_key[str(segment.id)] = segment
            by_key[segment.segment_key] = segment
        for module in self.modules:
            module.segments = [by_key[key] for key in module.segment_ids if key in by_key]
        return self


class AssignmentResponse(CamelResponse):
    id: UUID
    lesson: LessonSummaryResponse
    student_id: UUID
    class_id: UUID | None
    status: AssignmentStatus
    due_at: datetime | None
    available_from: datetime | None
    note: str | None = None
    note_authored_by: Literal["person"] = "person"
    cancellation_reason: str | None = None
    recall_withdrawn: bool = False
    #: The teacher who set this, by name. The note reaches the child
    #: attributed to a person, and the only names available were the lesson's
    #: author - a different teacher whenever somebody assigns a colleague's
    #: lesson - and the class's teacher list, which does not say which of them
    #: assigned it. Naming the wrong teacher is worse than naming none, so
    #: without this the child's screen had to sign "Your teacher".
    assigned_by_id: UUID | None = None
    assigned_by_name: str | None = None
    assigned_at: datetime


class AssignmentCreatedResponse(CamelResponse):
    assignment_ids: list[UUID]
    created_count: int
    #: Rows the request re-sent that already existed. A retry of a partially
    #: failed fan-out reports 0 created and N duplicate, rather than erroring.
    duplicate_count: int = 0


class AssignmentUpdatedResponse(CamelResponse):
    id: UUID
    status: AssignmentStatus
    due_at: datetime | None
    available_from: datetime | None


class ResumePointResponse(CamelResponse):
    """Where a child stopped, for the "pick up where you left off" screen. S48."""

    segment_id: UUID
    #: 1-based, counted over the parts the child can see.
    part_number: int
    part_count: int
    part_title: str | None = None
    #: Ready to show: "Part 2 of 5: Fractions", or "Part 2 of 5" untitled.
    label: str
    #: The child answered a check in this part and has not passed it yet, so
    #: Continue should reopen that check rather than move past it.
    stopped_at_unpassed_check: bool = False
    unpassed_check_question_id: str | None = None


class LessonSessionResponse(CamelResponse):
    session_id: UUID
    resumed: bool
    #: Where the child stopped, when this opens a lesson part-way through.
    #: Null for a first start, a review, and after startAgain. S48.
    resume_point: ResumePointResponse | None = None
    depth: Literal["standard", "lower"] = "standard"
    rerouted_from_session_id: UUID | None = None
    check_position: int | None = None
    check_resumable_until: datetime | None = None
    delivery_state: "SessionDeliveryResponse | None" = None
    segment_position: int = 0
    review_mode: bool = Field(
        default=False,
        description="Open the completed lesson for review, not as a new adaptive sitting.",
    )
    completed_at: datetime | None = None
    review_of_session_id: UUID | None = Field(
        default=None,
        description="Completed sitting whose saved attempts should be shown in review.",
    )


class LessonRerouteResponse(CamelResponse):
    session_id: UUID
    lesson_id: UUID
    depth: Literal["standard", "lower"]
    segment_position: int
    reason: Literal["nothing_landed", "not_attempted"]
    delivery_state: "SessionDeliveryResponse | None" = None


class ConceptOutcomeResponse(CamelResponse):
    """One concept, and how the check-in went on it."""

    concept_id: UUID | None = None
    concept_name: str
    asked: int
    correct: int


class LessonProgressResponse(CamelResponse):
    lesson_id: UUID
    status: LessonCompletionStatus
    module_position: int
    segment_position: int
    intelligence: dict[str, object]
    result_state: Literal["landed", "partly_landed", "nothing_landed", "not_attempted"] | None = (
        None
    )
    reroute: LessonRerouteResponse | None = None
    #: What the check-in actually showed, per concept. Empty when the child
    #: answered nothing, which is a different thing from getting nothing
    #: right and is why these are lists rather than counts. Ask B26.
    mastered_concepts: list[ConceptOutcomeResponse] = Field(default_factory=list)
    revisit_concepts: list[ConceptOutcomeResponse] = Field(default_factory=list)
    #: A sentence for the result screen, derived from the two lists above so
    #: it cannot disagree with them. Empty when there is nothing to say.
    result_note: str = ""
    #: Where the child is inside the after-lesson check, echoed back so a
    #: resumed check starts where it stopped. Null when not in one. Ask B49.
    check_position: int | None = None
    #: When a half-finished check stops being resumable: the end of the day it
    #: was started. Sent so two tablets agree on when it has lapsed rather
    #: than each deciding.
    check_resumable_until: datetime | None = None


class SocraticHandoffPrompt(CamelResponse):
    id: str
    prompt: str
    answer_type: Literal["single_choice", "multiple_choice", "numeric", "boolean", "text"] = (
        "single_choice"
    )
    options: list[CheckpointOption] = Field(default_factory=list)


class LessonQuestionAttemptResponse(CamelResponse):
    #: /me only, when the learner predicted before this check.
    calibration: AttemptCalibration | None = _sent_only_when_set()
    id: UUID
    lesson_id: UUID
    session_id: UUID
    question_id: str
    segment_id: UUID | None = None
    source: Literal["checkpoint", "assessment", "calculation"]
    attempt_number: int
    question: dict[str, object] = Field(description="Presented question without held answer fields")
    answer: JsonValue
    offline_marked: bool = False
    verification_status: Literal["server_verified", "unverified"] = "server_verified"
    correct: bool | None
    support_status: Literal["supported", "independent"] = "independent"
    comprehension_gate: ComprehensionGate | None = None
    reteaching: ReteachingResponse | None = None
    submitted_at: datetime
    result_state: Literal["landed", "partly_landed", "nothing_landed", "not_attempted"]
    handoff_to: Literal["socratic_panel"] | None = None
    handoff_available_at: datetime | None = Field(
        default=None,
        description=(
            "Guidance grace deadline; re-read attempts then if the question is still unresolved."
        ),
    )
    guided_prompts: list[SocraticHandoffPrompt] = Field(default_factory=list)
    #: S88: the check's own explanation and the answer as reviewed, sent once
    #: nothing is left to guess - a right answer, or a finished lesson's
    #: review. Null on a wrong answer the child can still retry, and null
    #: when the check has none. Not removed by STRIP_STUDENT_ANSWERS.
    explanation: str | None = None
    reviewed_answer: str | None = None
    advance_after_handoff: bool = Field(
        default=False,
        description=(
            "Always false. Panel completion never unlocks the section; retry the original check."
        ),
    )


class PersonReferenceResponse(CamelResponse):
    id: UUID
    first_name: str | None
    last_name: str | None = None
    age_band: AgeBand | None = None


class RecentProgressResponse(CamelResponse):
    lesson_id: UUID
    status: LessonCompletionStatus
    segment_position: int
    updated_at: datetime
    completed_at: datetime | None = None
    #: Enough to draw the row without a second read per lesson. A lesson a
    #: child started from the library could not appear at all without these.
    #: Ask B52.
    title: str = ""
    subject: str | None = None
    #: Segments the child plays, which is the denominator segmentPosition is
    #: counted against. Ask B51.
    segment_count: int = 0
    check_position: int | None = None
    check_resumable_until: datetime | None = None
    mastered_concepts: list[ConceptOutcomeResponse] = Field(default_factory=list)
    revisit_concepts: list[ConceptOutcomeResponse] = Field(default_factory=list)
    result_note: str = ""


class LearningWorkResponse(CamelResponse):
    lesson_id: UUID
    concept_id: UUID
    concept_name: str
    segment_id: UUID | None
    segment_position: int
    kind: Literal["review", "new_work"]
    review_question_id: str | None = None


class StudentDashboardResponse(CamelResponse):
    student: PersonReferenceResponse
    assignments: list[AssignmentResponse]
    recent_progress: list[RecentProgressResponse]
    onboarding_complete: bool = False
    next_work: LearningWorkResponse | None = None
    #: S85: true when there is nothing to do: onboarding finished, no
    #: assignment outstanding, and no next work, reviews included. Home says
    #: "You're all caught up" on this alone.
    caught_up: bool = False


class LearnerProfileSummaryResponse(CamelResponse):
    version: int
    observed_event_count: int
    last_evaluated_at: datetime | None


class SafeguardingAcknowledgementResponse(CamelResponse):
    event_id: UUID
    acknowledged_at: datetime
    acknowledged_by: UUID | None
    acknowledged_by_name: str | None
    note: str = "Safeguarding entry acknowledged. This is not a resolution."


class StudentProfileResponse(CamelResponse):
    student: PersonReferenceResponse
    profile: LearnerProfileSummaryResponse | None
    #: Different lessons this learner has finished, all time, by Nevo's own
    #: judgement (a marked check), never the app's claim. For "Profile built
    #: from N lessons". S25.
    completed_lesson_count: int = 0
    open_flag_count: int
    #: Whether the person reading teaches one of this child's classes. False
    #: for a Learning Support holder reading a child they do not teach. S55.
    viewer_teaches: bool = False
    #: The child's current classes, by name. S55.
    class_names: list[str] = Field(default_factory=list)
    classes: list[ClassOptionResponse] = Field(default_factory=list)
    safeguarding_acknowledgements: list[SafeguardingAcknowledgementResponse] = Field(
        default_factory=list
    )


class TeacherDashboardResponse(CamelResponse):
    teacher: PersonReferenceResponse
    classes: list[ClassOptionResponse]


class ClassLearningPulseResponse(CamelResponse):
    class_id: UUID
    class_name: str
    student_count: int
    engagement: float | None
    comprehension: float | None
    focus: float | None
    engagement_label: Literal[
        "Steady", "Mixed", "May benefit from support", "Still gathering a picture"
    ]
    comprehension_label: Literal[
        "Steady", "Mixed", "May benefit from support", "Still gathering a picture"
    ]
    focus_label: Literal["Steady", "Mixed", "May benefit from support", "Still gathering a picture"]
    #: The period these figures are read over (S105): the last 30 days.
    window_start: datetime | None = None
    window_end: datetime | None = None


class TeacherRecentActivityResponse(CamelResponse):
    id: str
    activity_type: str
    occurred_at: datetime
    title: str
    detail: str
    class_id: UUID | None = None
    student_id: UUID | None = None
    lesson_id: UUID | None = None
    action_target: str
    completed_count: int | None = None
    total_count: int | None = None


class TeacherHomeResponse(CamelResponse):
    class_learning_pulse: list[ClassLearningPulseResponse]
    recent_activity: list[TeacherRecentActivityResponse]
    #: S110: the engine's one sentence for "Good to know". Null means no
    #: card; null for everyone until Lydia approves the wording
    #: (nevo.insights.teacher_lines).
    good_to_know: str | None = None


class ClassInsightsNarrativeResponse(CamelResponse):
    #: Which of three things this is saying. Required, with no default: a
    #: default makes it optional in the schema, so a client could not rely on
    #: it being there and would be back to inferring the state from the
    #: length of some array - which is the thing this field exists to stop.
    #:
    #: Both strings below are always sent and neither is nullable. A quiet
    #: week is the engine having looked and found nothing, which is a finding
    #: worth telling a teacher in words; a null would read as a gap in the
    #: data. Branch on `state`, not on absence.
    state: ClassInsightState
    class_id: UUID
    class_name: str
    weekly_summary: str
    looking_ahead: str
    generated_at: datetime


class StudentSessionSectionResponse(CamelResponse):
    title: str
    note: str
    took_time: bool


class StudentSessionDetailResponse(CamelResponse):
    session_id: UUID
    lesson_id: UUID
    lesson_title: str
    occurred_at: datetime
    sittings: int
    narrative: str
    sections: list[StudentSessionSectionResponse]


class SegmentApprovalResponse(CamelResponse):
    """What approving one segment leaves the teacher looking at.

    The screen walks a lesson a segment at a time and needs to know when it
    has reached the end, so the counts come back with the approval rather than
    requiring a second read to find out whether the lesson is now assignable.
    """

    lesson_id: UUID
    segment_id: UUID
    approved_at: datetime | None
    #: Null on segments approved before the gate existed - nobody did approve
    #: those, and naming a teacher who had not would be a false record.
    approved_by: UUID | None
    approved_segment_count: int
    segment_count: int
    #: True once every segment is approved, which is when the lesson can be
    #: assigned to a class.
    lesson_approved: bool


class StudentSessionSummaryResponse(CamelResponse):
    """One sitting, enough to list it and open it.

    The detail read has always been right, and unreachable: its id appeared
    on nothing a teacher could already have, so the panel that opens from a
    list had no list to open from.
    """

    session_id: UUID
    lesson_id: UUID
    lesson_title: str
    occurred_at: datetime
    #: Null while the child is still in the lesson.
    ended_at: datetime | None = None
    completion_status: LessonCompletionStatus
    #: How far through they were when the sitting ended, in the segment keys
    #: the lesson itself uses.
    exit_position: str | None = None
    #: Which sitting of this lesson this was for this child - a second visit
    #: to the same lesson means something different from a first.
    sitting: int
    #: What the child did, counted rather than interpreted.
    signal_count: int
    #: S106: one line about the sitting from its check-in. Null keeps the
    #: status words; null for every sitting until Lydia approves the wording
    #: (nevo.insights.teacher_lines).
    note: str | None = None


class StudentSessionListResponse(CamelResponse):
    student_id: UUID
    sessions: list[StudentSessionSummaryResponse]
    total: int
    limit: int
    offset: int


class ChunkRereadResponse(CamelResponse):
    chunk_id: str
    reread_count: int
    time_in_chunk_ms: int | None = None


class SegmentCompletionResponse(CamelResponse):
    segment_id: UUID
    segment_key: str
    title: str | None
    sequence_order: int
    assigned_student_count: int
    completion_count: int
    completion_rate: float
    average_time_seconds: float | None
    slowdown_count: int = Field(
        description="Number of learner section timings above the class slowdown threshold."
    )
    note: str | None = Field(
        description=(
            "Server-authored, non-scoring prose. Present for each section where a "
            "slowdown was observed, or where started work has low completion."
        )
    )
    chunk_rereads: list[ChunkRereadResponse] = Field(
        default_factory=list,
        alias="chunkRereads",
        description=(
            "Backend-derived returns to chunks already passed. Empty means no "
            "chunk evidence exists; it is not a reported zero."
        ),
    )


class FormatOnMaterialCount(CamelResponse):
    format: str
    sections_worked: int
    sections_landed: int


class RecentFormatOnMaterial(CamelResponse):
    """S111: which format carried this material's recent sections. About the
    material, never a child."""

    #: The format with the most sections landed, then the most worked.
    format: str
    by_format: list[FormatOnMaterialCount]
    window_start: datetime
    window_end: datetime


class LessonClassProgressResponse(CamelResponse):
    #: S111: null below five sections worked in the 30-day window.
    recent_format_on_this_material: RecentFormatOnMaterial | None = None
    lesson_id: UUID
    class_id: UUID
    assigned_student_count: int
    finished_student_count: int = Field(
        description=(
            "S1: how many of the counted children have a finished sitting of this "
            "lesson (the same verified finish the profile and next-work reads use)."
        )
    )
    opened_at: datetime | None = Field(
        description=(
            "S1: when the lesson was opened to this class: the earliest of its open "
            "assignments to these children (availableFrom when set, else when it was "
            "assigned). Null when nobody in the class has it."
        )
    )
    segments: list[SegmentCompletionResponse]
    slowest_segment_id: UUID | None
    slowdown_note: str | None


class ConnectionResponse(CamelResponse):
    class_id: UUID
    status: str
    school_code: str | None = None
    onboarding_token: str | None = None
    expires_at: datetime | None = None


class OfflinePackageModalityVariants(CamelResponse):
    """The four variants, as the offline package nests them.

    Nested under one key here, unlike the lesson detail read which carries
    them as four fields on the segment. That difference is the reason this
    is not a LessonDetailResponse and had to be written down. Ask B60.
    """

    text: dict[str, object] | None = None
    visual: dict[str, object] | None = None
    audio: dict[str, object] | None = None
    interactive: InteractiveVariant | None = None
    calculation: dict[str, object] | None = None


class OfflinePackageSegment(CamelResponse):
    """One segment inside lesson.json."""

    id: UUID
    #: The segment key, under "key" rather than "segmentKey".
    key: str
    title: str | None = None
    body: str
    reading_chunks: list[ReadingChunk] = Field(default_factory=list)
    reading_groups: list[ReadingGroup] = Field(default_factory=list)
    content_type: LessonContentType
    sequence_order: int
    available_modalities: list[str] = Field(default_factory=list)
    available_formats: list[str] = Field(default_factory=list)
    recommended_format: Literal["text", "audio", "visual", "interactive"] | None = None
    delivery_preference: SegmentChoice | None = None
    primary_modality: Literal["text", "visual", "audio", "interactive"] | None = None

    @model_validator(mode="before")
    @classmethod
    def authored_delivery(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            variants = value.get("modalityVariants", value.get("modality_variants")) or {}
            modes = segment_modalities(
                value.get("contentType", value.get("content_type")),
                value.get("availableModalities", value.get("available_modalities", [])),
                variants.get("calculation"),
            )
            value["availableModalities"] = modes
            selected = value.get("primaryModality", value.get("primary_modality"))
            value["primaryModality"] = (
                selected if selected in modes else modes[0] if modes else None
            )
        return value

    modality_variants: OfflinePackageModalityVariants = Field(
        default_factory=OfflinePackageModalityVariants
    )
    #: Bundled so a cached lesson still adapts with no network. An adaptation
    #: that cannot reach its text is not one.
    depth_variants: dict[str, object] | None = None
    comprehension_checkpoints: list[ComprehensionCheckpoint] = Field(default_factory=list)

    #: As on the online segment (S47).
    @computed_field  # type: ignore[prop-decorator]
    @property
    def numerals(self) -> list[NumeralResponse]:
        return numeral_payloads(self.body)

    #: As on the online segment (S35).
    @computed_field  # type: ignore[prop-decorator]
    @property
    def mechanism(self) -> Literal["co_construction", "interactive", "explanation"]:
        from nevo.harness.trace import block_mechanism

        return cast(
            Literal["co_construction", "interactive", "explanation"],
            block_mechanism(self.modality_variants.calculation, self.modality_variants.interactive),
        )


class OfflinePackage(CamelResponse):
    """lesson.json, the file inside the offline archive. Ask B60.

    **Not** a LessonDetailResponse. It is a narrower, differently shaped
    thing - the variants are nested, the segment key is "key", and none of
    the review or authorship fields are present - so a client validating it
    as a lesson detail would reject a correct package.

    Media is referenced by URL and not bundled, which is why a cached lesson
    is text-only offline.
    """

    id: UUID
    generated_at: datetime | None = None
    expires_at: datetime | None = None
    comprehension_policy: ComprehensionPolicy = Field(default_factory=ComprehensionPolicy.current)
    title: str
    #: The parser version the lesson was built by, so a client can tell a
    #: cached package from a newer parse of the same lesson.
    version: str | None = None
    modules: list[LessonModuleResponse] = Field(default_factory=list)
    recap: str | None = Field(
        default=None,
        description=(
            "Always present in JSON. Null means this lesson has no recap and does not "
            "prevent offline completion."
        ),
    )
    assessment: list[ComprehensionCheckpoint] = Field(default_factory=list)
    segments: list[OfflinePackageSegment] = Field(default_factory=list)
    marking_key_versions: dict[str, str] = Field(default_factory=dict)


class OfflineManifestResponse(CamelResponse):
    lesson_id: UUID
    version: int
    segment_count: int
    generated_at: datetime
    expires_at: datetime | None = None
    package_url: str
    #: The size of the package the Downloads screen is about to fetch, in
    #: bytes. The screen was drawing a size it had no way of knowing, so it
    #: had to either guess or leave it blank. Measured from the archive this
    #: manifest describes, not estimated. Ask B31.
    size_bytes: int = 0
    #: Which segments the package actually contains.
    #:
    #: The manifest has always carried this and the response model did not
    #: declare it, so it was built, stored on the download record, read back
    #: by the revocation check - and then dropped on the way out, because an
    #: undeclared field does not survive the response model. The app never
    #: saw it. It does not need it; declaring it only makes the handoff match
    #: what the manifest says it is. T10, 19 November.
    included_segment_ids: list[UUID] = Field(default_factory=list)
    #: The files inside the archive, so a client knows what it is caching
    #: before it opens it.
    files: list[str] = Field(default_factory=lambda: ["lesson.json", "manifest.json"])
    #: What the package does not contain. Media is referenced by URL and is
    #: not bundled, so a lesson cached this way is text-only offline - which
    #: the Downloads screen should say rather than discover.
    includes_media: bool = False


class OfflineDownloadResponse(CamelResponse):
    id: UUID
    manifest: OfflineManifestResponse


class UploadCreatedResponse(CamelResponse):
    upload_id: UUID
    status: UploadStatus
    stage: UploadStage
    reused: bool = False
    review_ready: bool = False
    #: While it is being prepared: how long it is expected to take.
    time_estimate: "UploadTimeEstimate | None" = None


class BatchUploadItemResponse(CamelResponse):
    """One file's outcome inside a batch upload."""

    filename: str
    accepted: bool
    upload_id: UUID | None = None
    status: UploadStatus | None = None
    stage: UploadStage | None = None
    #: Why this file was not accepted. Populated only when accepted is false.
    error: str | None = None
    reason_code: UploadReasonCode | None = None
    #: S153: always false here, since nothing is read yet at submit; the
    #: status read carries needsLook once the file is read.
    needs_look: bool = False


class BatchUploadResponse(CamelResponse):
    """Result of submitting several files at once.

    One bad file does not fail the batch: each file reports its own outcome so
    the picker can show which landed and which need attention.
    """

    uploads: list[BatchUploadItemResponse]
    accepted_count: int
    rejected_count: int


class UploadSegmentDocument(CamelResponse):
    """A named row for the structure review screen.

    Modules reference segments by key, so without this the third level of the
    review is a count rather than named rows, and a batch screen can only show
    filenames because titles would mean polling every upload separately.
    """

    segment_key: str
    title: str | None
    content_type: LessonContentType
    sequence_order: int
    estimated_minutes: int = 0
    needs_review: bool = False
    #: S153: worth a glance, with the one reason: section_not_formatted (the
    #: text came through but kept no structure) or boundary_unclear (where the
    #: section starts or ends in the source was not clear).
    uncertain: bool = False
    uncertain_reason: Literal["section_not_formatted", "boundary_unclear"] | None = None


UploadLookReason = Literal["pages_not_read", "section_not_formatted", "boundary_unclear"]


class UploadTimeEstimate(CamelResponse):
    """How long an upload still being prepared has to go (nevo.content_parsing.upload_eta).

    Learned from real uploads of the same kind, refined by the stage reached.
    Present only while the upload is pending or processing.
    """

    total_seconds: int = Field(description="The whole upload, as now expected.")
    seconds_remaining: int = Field(
        description="Never negative. 0 with runningLong once past the estimate."
    )
    running_long: bool = Field(
        description="Past the estimate: show that it is nearly there, not a countdown."
    )
    based_on: int = Field(description="Past uploads behind the figure; 0 is the default.")
    same_kind: bool = Field(
        default=False,
        description=(
            "True only when the figure comes from past uploads of this same kind "
            "(PDF, Word, text). False for a pooled or default figure (Lydia's L189)."
        ),
    )


class UploadStatusResponse(CamelResponse):
    id: UUID
    status: UploadStatus
    stage: UploadStage
    time_estimate: UploadTimeEstimate | None = None
    review_ready: bool = False
    media_preparation: "MediaPreparation | None" = None
    #: Lesson title for this upload, so a batch screen can show titles rather
    #: than filenames from the one poll it already makes.
    lesson_title: str | None = None
    #: Every segment the parse produced, in order. Modules point at these by
    #: segmentKey.
    segments: list[UploadSegmentDocument] = Field(default_factory=list)
    failed_pages: list[int] = Field(
        default_factory=list,
        description=(
            "1-based PDF pages whose text could not be extracted; AI formatting "
            "failures with text retained in fallback sections are not missing pages."
        ),
    )
    structure: "UploadStructureDocument"
    #: S114: the sections and modules found so far, while the rest of the
    #: upload (pictures, narration, levels) is still being made. Read only:
    #: the structure can be changed once reviewReady. Null before sections
    #: are found and once the upload is ready (structure then has it all).
    structure_so_far: "UploadStructureSoFar | None" = None
    #: S153: "A quick look needed", and why: pages_not_read (pages that
    #: didn't come through) and the sections' own reasons.
    needs_look: bool = False
    needs_look_reasons: list[UploadLookReason] = Field(default_factory=list)
    #: Raw, for reporting. Whatever the driver or the provider said, which is
    #: not prose and was never meant to be shown to a teacher.
    error: str | None
    #: A sentence that promises to be prose, for the screen. Null unless the
    #: parse failed. Where we cannot say anything specific it says so plainly
    #: rather than paraphrasing the exception.
    failure_reason: str | None = None
    reason_code: UploadReasonCode | None = None
    #: The reference a teacher can quote for a failed parse - the same twelve
    #: hex characters an unhandled error carries, and in the log beside it.
    incident_id: str | None = None


class UploadStructureSoFar(CamelResponse):
    """S114: what an upload still being prepared has found so far."""

    segments: list["UploadSegmentDocument"] = Field(default_factory=list)
    modules: list["UploadModuleDocument"] = Field(default_factory=list)


class UploadModuleDocument(CamelResponse):
    title: str
    sequence_order: int
    segment_ids: list[str]
    recap: str | None = None
    preview: str | None = None


class UploadLessonDocument(CamelResponse):
    """One lesson produced by an upload.

    A unit or term scope can legitimately parse into several lessons; this is
    the unit that carries its own modules.
    """

    #: Omit to split off a new lesson. The server mints the id, because a
    #: client should not have to invent identity for a row it does not own -
    #: and a client-minted id would be silently discarded at confirm anyway.
    #: Confirm returns lessonIds aligned with this list, so a new lesson can
    #: be matched back by position.
    lesson_id: UUID | None = None
    title: str
    sequence_order: int
    modules: list[UploadModuleDocument] = Field(default_factory=list)
    #: S69: "short" (too few sections to split) or "not_proposed"; null
    #: when there are modules.
    no_modules_reason: Literal["short", "not_proposed"] | None = None
    #: S153: the first uncertain section's reason, for the worth-a-glance dot.
    uncertain: bool = False
    uncertain_reason: Literal["section_not_formatted", "boundary_unclear"] | None = None
    segment_ids: list[str] = Field(
        default_factory=list, description="Ordered segment keys for a lesson without modules."
    )


class UploadStructureDocument(CamelResponse):
    """What an upload has produced so far.

    Every field is optional because a job is polled from the moment it is
    created, and a job that is still parsing has produced nothing yet. These
    were required, so the one route a client polls answered 500 for the whole
    window it exists to report on: a freshly created job carries an empty
    structure, and validating an empty object against required fields fails
    on the way out rather than on the way in.
    """

    #: The editable title of the uploaded unit or lesson.
    title: str | None = None
    #: How many pages the source had, so a parse in progress can be reported
    #: as "page 12 of 40" rather than as a spinner.
    #:
    #: Derived from the [Page N] markers the extractor already writes into the
    #: source, so nothing new is stored and an old job simply answers null.
    #: failedPages gave the numerator and never the denominator, which is why
    #: "three pages failed" could not be read as good or catastrophic.
    #: T11, 20 November.
    page_total: int | None = Field(default=None, alias="pageTotal")
    #: Editable segment rows. Modules continue to reference them by key.
    segments: list[UploadSegmentDocument] = Field(default_factory=list)
    #: The full set of lessons this upload produced. A `lesson` scope yields
    #: one; a `unit` or `term` scope can yield several. Empty while parsing.
    lessons: list[UploadLessonDocument] = Field(default_factory=list)
    #: First lesson's id. Retained so existing single-lesson clients keep
    #: working; prefer `lessons` for anything that can produce more than one.
    #:
    #: Null until the parse lands a lesson, which is the whole of `processing`.
    #: A client polling for readiness should read `status`, not this.
    lesson_id: UUID | None = None
    #: First lesson's modules, retained for the same reason.
    modules: list[UploadModuleDocument] = Field(default_factory=list)
    #: First lesson's reason for having none (S69).
    no_modules_reason: Literal["short", "not_proposed"] | None = None
    review_notes: list[dict[str, object]] = Field(default_factory=list)


class UploadStructureResponse(CamelResponse):
    id: UUID
    structure: UploadStructureDocument
    can_undo: bool | None = None


class UploadConfirmedResponse(CamelResponse):
    #: The first lesson produced. Retained so single-lesson clients keep
    #: working; prefer lessonIds when a unit can split.
    lesson_id: UUID
    lesson_ids: list[UUID] = Field(default_factory=list)
    status: UploadStatus


class UploadCancelledResponse(CamelResponse):
    upload_id: UUID
    status: UploadStatus


class UploadRetryResponse(CamelResponse):
    upload_id: UUID
    #: The retry runs behind the response, so poll GET /uploads/{uploadId}
    #: until status leaves processing. The structure here is the one being
    #: replaced, kept so a review screen has something to show meanwhile.
    status: str
    stage: str
    pages_retried: list[int]
    structure: UploadStructureDocument


class AttentionFlagResponse(CamelResponse):
    seen_by_me: bool = False
    seen_at: datetime | None = None
    id: UUID
    student_id: UUID
    #: S104: who and which class, as the roster reads carry them. The class is
    #: the child's current one; null for a child in no class.
    student_first_name: str | None = None
    student_last_name: str | None = None
    class_id: UUID | None = None
    class_name: str | None = None
    flag_type: AttentionFlagType
    description: str
    generated_at: datetime
    acknowledged: bool
    acknowledged_at: datetime | None = None
    acknowledged_by: UUID | None = None
    acknowledged_by_name: str | None = None
    resolved_at: datetime | None = None
    evidence_series: list[float] = Field(default_factory=list)
    action_targets: list[str] = Field(default_factory=list)


class RecommendationAction(CamelResponse):
    kind: Literal["open_lesson", "open_profile"]
    label: str
    #: A teacher route, for the same check as a notification link.
    target: str


class InterventionResponse(CamelResponse):
    id: UUID
    student_id: UUID
    #: For the class read (S108), so a row can name the child.
    student_first_name: str | None = None
    #: S150: with the first name, so two children called Amara differ.
    student_last_name: str | None = None
    lesson_id: UUID | None = None
    recommendation_text: str
    generated_at: datetime
    #: S108: where acting on this leads - the lesson when there is one, else
    #: the child's profile.
    action: RecommendationAction | None = None


class ProfileAliasResponse(CamelResponse):
    student_id: UUID
    status: Literal["observed", "not_observed_yet"]
    observed_event_count: int | None = None


class SchoolHealthResponse(CamelResponse):
    school_id: UUID
    student_count: int
    active_students_last30_days: int = Field(alias="activeStudentsLast30Days")
    completed_lesson_sessions: int
    participation_rate: float


class OutcomePeriodResponse(CamelResponse):
    #: The month's first day, or the week's Monday.
    period: date
    #: The two counts are given for the whole school only. The rates are null
    #: where a year group has too few learners to report.
    sessions: int | None = None
    completed_sessions: int | None = None
    completion_rate: float | None = None
    average_adaptations: float | None = None
    withheld_label: str | None = None


class OutcomesResponse(CamelResponse):
    school_id: UUID
    #: Null for the whole school.
    year_group: str | None = None
    interval: Literal["month", "week"] = "month"
    outcomes: list[OutcomePeriodResponse]


class EngineReadingConfig(CamelResponse):
    """Server inference parameters, returned for transparency rather than direct UI control."""

    target_words_per_minute: int = 120
    segment_word_target: int = 180
    font_scale: float = 1.0
    line_spacing: float = 1.5
    contrast: Literal["standard", "soft"] = "standard"


class EnginePacingConfig(CamelResponse):
    """Server inference parameters; the client reports timing and does not apply these."""

    response_time_target_ms: int = 2_500
    attention_window_minutes: int = 12


class EngineSupportConfig(CamelResponse):
    """Where the support ladder starts for this child."""

    initial_scaffold_level: ScaffoldingLevel = Field(
        default=ScaffoldingLevel.STANDARD,
        description=(
            "Client-applied starting level for calculation scaffolds. A child with "
            "configured=false receives standard. strong shows scaffold, prompt and "
            "available hint; standard shows scaffold and prompt; light shows prompt "
            "and equation without the scaffold; none shows the authored problem with "
            "no added support. Support dots only reflect this state."
        ),
    )
    #: Segments between comprehension checks. Closer together for a child the
    #: baseline put at the lower end of working memory.
    comprehension_check_interval: int = Field(
        default=3,
        description=(
            "Maximum desired gap between authored checks. The client never invents a "
            "question; it presents the next checkpoint carried by the lesson. Parsing "
            "and teacher review are responsible for supplying sufficient checkpoints."
        ),
    )
    #: True when the number accommodation is active for this child: every
    #: calculation is worked a step at a time and a bare answer is never the
    #: first thing shown. Ask B21.
    #:
    #: The accommodation was being inferred and reported and nothing acted on
    #: it, while the staff-facing copy said "Nevo works through number
    #: problems a step at a time" - which was not true of anything the engine
    #: did. This is the directive that makes the sentence true.
    number_problems_step_by_step: bool = Field(
        default=False,
        description=(
            "When true, force authored calculation steps to be shown one at a time. "
            "When false, do not add that override; a co-construction variant may still "
            "be stepwise because that is how the lesson itself was authored."
        ),
    )
    #: True when the reading accommodation is active: text arrives in shorter
    #: pieces and narration is offered rather than buried.
    shorter_text_blocks: bool = Field(
        default=False,
        description=(
            "When true, use the readingChunks supplied by the server. The client must "
            "not split prose itself. A lesson without chunks falls back to its body."
        ),
    )
    pause_between_segments: bool = False
    numerical_visuals: bool = False
    simplified_layout: bool = Field(
        default=False, description="Reduce competing on-screen material; not a learner label."
    )


class EngineConfig(CamelResponse):
    """The engine's settings for one child, typed rather than a loose bag.

    It was ``dict[str, object]``, so a client could read it and had no way to
    know what was in it or when a key disappeared. The shape has been stable
    since it was written; this states it. Ask B24.
    """

    version: int = 1
    reading: EngineReadingConfig = Field(default_factory=EngineReadingConfig)
    pacing: EnginePacingConfig = Field(default_factory=EnginePacingConfig)
    support: EngineSupportConfig = Field(default_factory=EngineSupportConfig)
    generated_from_baseline_at: datetime | None = None


class SessionDeliveryResponse(CamelResponse):
    engine_config: EngineConfig
    accommodations: list[AccommodationType]
    captured_at: datetime
    segment_choices: dict[str, SegmentFormatChoice] = Field(default_factory=dict)
    lesson_preferences: LessonChoice = Field(default_factory=LessonChoice)
    recommendations: dict[str, str] = Field(default_factory=dict)


class EngineConfigResponse(CamelResponse):
    student_id: UUID
    configured: bool
    engine_config: EngineConfig
    baseline_version: int | None


class SessionStateResponse(CamelResponse):
    """Everything a lesson needs at the moment it starts. Ask B24.

    One read instead of three. Architecture v3.0 specifies this and it was
    never built, so a client opening a lesson had to fetch the engine
    configuration, the accommodations and the consent gate separately and
    hope they agreed with each other.
    """

    student_id: UUID
    #: False until a baseline has been taken. The engine still has defaults,
    #: and they are returned rather than null, so a lesson can start.
    configured: bool
    engine_config: EngineConfig
    baseline_version: int | None
    #: What has been turned on for this child, by name. Empty is a real
    #: answer and means no overrides, not that nobody looked.
    accommodations: list[AccommodationType] = Field(default_factory=list)
    #: Whether this child may learn at all right now, so the lesson does not
    #: start and then stop.
    consent_state: Literal["given", "pending", "withdrawn"] = "pending"


class AdaptationResponse(CamelResponse):
    id: UUID
    student_id: UUID
    lesson_id: UUID
    lesson_title: str
    timestamp: datetime
    event_type: str
    trigger: str
    adaptation: str
    suppressed: bool


class ConversationEvidenceResponse(CamelResponse):
    student_id: UUID
    period_days: int
    interaction_count: int
    categories: dict[str, int]
    category_labels: dict[str, str] = Field(default_factory=dict)
    helpful_response_rate: float | None
    privacy: Literal["aggregate_only", "withheld_below_minimum"]
    minimum_interactions: int = 3


class MisconceptionResponse(CamelResponse):
    concept_id: UUID
    concept_name: str
    pattern: str
    student_count: int
    description: str


class TransformationMetricsResponse(CamelResponse):
    scope: Literal["student", "cohort", "school"]
    student_count: int
    lessons_transformed: int
    transformation_runs: int
    lesson_sessions: int
    adaptations_applied: int
    adaptations_per_session: float


class ConceptProgressResponse(CamelResponse):
    concept_id: UUID
    lesson_id: UUID | None
    name: str
    subject: str | None
    understanding: float | None
    reading: float | None
    practice_count: int
    #: S109: true when the engine judges reading may be affecting results in
    #: this concept ("Reading may be affecting results in {concept}"). Absent
    #: means not drawn; never sent to the child.
    reading_may_affect: bool | None = None


class LessonProgressItemResponse(CamelResponse):
    lesson_id: UUID
    title: str
    status: str
    module_position: int
    segment_position: int
    position_base: Literal[0] = 0
    module_number: int
    segment_number: int
    updated_at: datetime
    #: S86, for the subject page's markers. Minutes across this child's
    #: finished sittings (a sitting left open counts up to two hours); null
    #: before one ends.
    minutes_spent: float | None = None
    #: The lesson's own plan, in minutes; null when it has none.
    estimated_minutes: int | None = None
    #: A finished lesson's time against its plan, never a speed of the child.
    pace: Literal["quicker_than_planned", "about_as_planned", "longer_than_planned"] | None = None
    #: Nevo's line about the last sitting, the dashboard's resultNote. Null
    #: when there is nothing to say.
    note: str | None = None


class StudentProgressResponse(CamelResponse):
    student_id: UUID
    subject: str | None
    mastery_average: float | None
    concepts: list[ConceptProgressResponse]
    lessons: list[LessonProgressItemResponse]
    reflection: str
    #: The same thing in a few words, for the Progress frame, which draws a
    #: short note per subject and had only a paragraph to draw it from. Not a
    #: truncation of the reflection - written short. Ask B29.
    note: str = ""
    #: "N of M topics done", as the card draws it. A topic is done when
    #: understanding has passed the threshold the engine treats as learned;
    #: the total is the topics this child has actually met, not the whole
    #: curriculum, because a denominator a child has never seen makes early
    #: progress read as failure. Ask B53.
    topics_done: int = 0
    topics_total: int = 0
    #: "Working on X" - the topic with the most practice behind it that is
    #: not done yet. Empty when every topic met so far is done, or none has
    #: been met.
    current_topic: str = ""
    highlights: list[str]


class RejectedPreferenceResponse(CamelResponse):
    category: str
    reason: str


class NotificationPreferencesWriteResponse(CamelResponse):
    """Result of saving notification preferences.

    Partial success is reported rather than failing the batch: valid rows are
    saved and unknown categories come back named, so a settings screen can
    show what landed and what did not.
    """

    preferences: list[NotificationPreferenceResponse]
    saved_count: int
    rejected: list[RejectedPreferenceResponse] = Field(default_factory=list)

from dataclasses import dataclass
from enum import StrEnum


class InvitableRole(StrEnum):
    """The roles a school administrator can invite into their school.

    A subset of UserRole on purpose. Administrators are created by school
    registration, and parents by the consent link - the only place the child
    they belong to is known.

    A child is not invitable, and never was in practice. SCRUM-215.

    A child has no email address: they are identified by their Student ID,
    scoped by their school's four-character code, and authenticated by a PIN.
    They appear on the roster when the school uploads it and they join through
    their teacher, who reads the code out. Nothing is ever sent to a child.

    So an endpoint accepting an invitation for a student could only do one of
    two things - send mail to nobody, or send a child's join link to a
    parent's address - and neither is a path anybody designed. The parent
    consent link is unaffected: that is a parent path, tokenised per
    parent-and-child pair, and it is the only link that goes out on a child's
    behalf.
    """

    TEACHER = "teacher"


class UserRole(StrEnum):
    """Primary account role.

    Session timeouts and permission scopes are derived from this role
    downstream (SCRUM-17 / SCRUM-18). ``senco_admin`` and ``other_admin``
    are kept distinct because they carry different session timeouts.
    """

    STUDENT = "student"
    TEACHER = "teacher"
    SENCO_ADMIN = "senco_admin"
    OTHER_ADMIN = "other_admin"
    PARENT_GUARDIAN = "parent_guardian"


class AuthMethod(StrEnum):
    """How an account (or a school by default) authenticates."""

    EMAIL_PASSWORD = "email_password"
    PIN = "pin"
    SSO = "sso"


class SsoProvider(StrEnum):
    MICROSOFT = "microsoft"
    GOOGLE = "google"


class SsoFirstUseDestination(StrEnum):
    OBSERVED_INTERACTION = "observed_interaction"
    HOME_DASHBOARD = "home_dashboard"


class RosterSyncStatus(StrEnum):
    #: Started, and still walking the provider's pages.
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL_MANUAL_REVIEW = "partial_manual_review"
    FAILED = "failed"


class RosterSyncIssueStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class SsoConnectionStatus(StrEnum):
    """Health of a school's live SSO integration.

    ``NEEDS_ATTENTION`` is a recovery state, not an error state: sign-in and
    rostering keep working on cached data, and the admin is asked to
    reauthorise. ``DISCONNECTED`` is always deliberate and never deletes
    accounts.
    """

    CONNECTED = "connected"
    NEEDS_ATTENTION = "needs_attention"
    DISCONNECTED = "disconnected"


class UserStatus(StrEnum):
    """Lifecycle state of an account."""

    ACTIVE = "active"
    INVITED = "invited"
    DEACTIVATED = "deactivated"


class SchoolEnrollmentBand(StrEnum):
    """Commercial enrollment banding for a school.

    Assumption (not fixed by the ticket): named size tiers. Confirm the exact
    band boundaries against Backend Architecture Section 2 in review.
    """

    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"
    VERY_LARGE = "very_large"


class ConsentStatus(StrEnum):
    """Frontend-visible lifecycle of required learner consent."""

    NOT_SENT = "not_sent"
    PENDING = "pending"
    CONFIRMED = "confirmed"
    WITHDRAWN = "withdrawn"


class ConsentType(StrEnum):
    """What a consent record grants.

    Each is asked and answered on its own. A parent agreeing to their child
    using Nevo has not thereby agreed to anything else, which is the whole
    point of the fourth one below.
    """

    DATA_PROCESSING = "data_processing"
    CAMERA = "camera"
    OFFLINE_STORAGE = "offline_storage"
    #: Sending lesson text to Anthropic, OpenAI and YarnGPT, which are outside
    #: Nigeria. Separate from DATA_PROCESSING by agreement: consenting to a
    #: child using Nevo is not consenting to their material leaving the
    #: country, and one tick covering both would be neither affirmative nor
    #: specific.
    CROSS_BORDER_TRANSFER = "cross_border_transfer"


class ConsentMethod(StrEnum):
    """How a consent confirmation was obtained.

    Assumption (not enumerated by the ticket). Confirm against the consent
    collection design in SCRUM-20 during review.
    """

    WRITTEN = "written"
    VERBAL = "verbal"
    EMAIL = "email"
    DIGITAL = "digital"


class NotificationCategory(StrEnum):
    """Notification streams a user can mute independently.

    Enumerated so a typo is rejected rather than silently creating a phantom
    preference row that mutes nothing. Adding a stream here is a one-line
    change; a category absent from this list is a 422, not a silent no-op.
    """

    ASSIGNMENTS = "assignments"
    MESSAGES = "messages"
    ATTENTION = "attention"
    REPORTS = "reports"
    CONSENT = "consent"
    BILLING = "billing"
    ACCOUNT = "account"
    #: The teachers' weekly notice, governed by the settings screen's
    #: "Weekly summary" switch (L109, S45). It was filed under attention, so
    #: that switch had nothing to govern.
    WEEKLY_SUMMARY = "weekly_summary"
    #: A new entry on the safeguarding list (S24). Its own switch, so muting
    #: modality shifts does not also mute safeguarding.
    SAFEGUARDING = "safeguarding"
    #: S101: what a child's school sends its parents. The "Email updates" row
    #: on a parent's settings screen (parent-70) governs its email.
    SCHOOL_UPDATES = "school_updates"


class NotificationType(StrEnum):
    """What a notification is about.

    Drives the icon and the navigation target, so the console needs the set to
    be closed rather than guessing from a free string.
    """

    ATTENTION_SUMMARY = "attention_summary"
    MODALITY_SHIFT = "modality_shift"
    CONCEPT_SUPPORT_NEEDED = "concept_support_needed"
    PIN_RESET_REQUESTED = "pin_reset_requested"
    DEACTIVATED_STUDENT_SUPPORT_REQUESTED = "deactivated_student_support_requested"
    ADMIN_WELCOME = "admin_welcome"
    CONSENT_ACTION_REQUIRED = "consent_action_required"
    ROSTER_SYNC_COMPLETED = "roster_sync_completed"
    ROSTER_SYNC_NEEDS_ATTENTION = "roster_sync_needs_attention"
    INVOICE_ISSUED = "invoice_issued"
    PAYMENT_CLEARED = "payment_cleared"
    #: S97: a payment the bank returned or reversed, so its invoice is
    #: unpaid again. To the school's Billing admins (S144) and its billing
    #: contacts, never to a child or a parent.
    PAYMENT_REVERSED = "payment_reversed"
    SSO_NEEDS_ATTENTION = "sso_needs_attention"
    #: A child's own bell, which was always empty: every type above addresses
    #: a teacher or an administrator, so nothing could ever be addressed to a
    #: learner. Ask B34.
    #:
    #: Deliberately few, and none of them about performance. A child is told
    #: that something is waiting for them or ready for them - never that they
    #: are behind, and never anything another child's work is the measure of.
    LESSON_ASSIGNED = "lesson_assigned"
    REVIEW_DUE = "review_due"
    TEACHER_REPLIED = "teacher_replied"
    #: Their own account changed under them - a new PIN after a reset, or an
    #: adult turning the account back on. Without it a child meets a PIN that
    #: no longer works and has no idea why.
    SIGN_IN_CHANGED = "sign_in_changed"
    #: A new entry on the school's safeguarding list, to each Learning
    #: Support holder (S16, 25 November 2026).
    SAFEGUARDING_FLAG = "safeguarding_flag"
    #: S101: a school's update to the parents of a class or of one child.
    SCHOOL_UPDATE = "school_update"


#: Which preference switch governs each kind of notification.
#:
#: A teacher could mute a category and still receive everything in it, because
#: nothing on a notification said which category it belonged to - the
#: preference had seven switches and no notification could be matched to any of
#: them. Derived from the type rather than stored beside it, so the two cannot
#: disagree and no existing row needs correcting.
#: Empty until now, which meant ``notification_category`` answered None for
#: every type in the product and no switch on the settings screen could mute
#: anything at all. The mechanism was built and never connected.
NOTIFICATION_CATEGORY_BY_TYPE: dict[NotificationType, NotificationCategory] = {
    NotificationType.ATTENTION_SUMMARY: NotificationCategory.WEEKLY_SUMMARY,
    NotificationType.MODALITY_SHIFT: NotificationCategory.ATTENTION,
    NotificationType.CONCEPT_SUPPORT_NEEDED: NotificationCategory.ATTENTION,
    NotificationType.PIN_RESET_REQUESTED: NotificationCategory.ACCOUNT,
    #: A colleague asking an administrator to do something, not a change to
    #: the administrator's own account. Filed under ACCOUNT - the switch the
    #: settings screen calls Platform - it meant an admin who muted platform
    #: notices stopped hearing teachers asking for help with a locked-out
    #: child. MESSAGES is the switch for a person asking a person.
    #:
    #: PIN_RESET_REQUESTED above has the same shape and is left alone,
    #: because nobody has asked for that one to move and it is a decision
    #: about which switch governs it rather than a defect.
    NotificationType.DEACTIVATED_STUDENT_SUPPORT_REQUESTED: NotificationCategory.MESSAGES,
    NotificationType.ADMIN_WELCOME: NotificationCategory.ACCOUNT,
    NotificationType.CONSENT_ACTION_REQUIRED: NotificationCategory.CONSENT,
    NotificationType.SCHOOL_UPDATE: NotificationCategory.SCHOOL_UPDATES,
    NotificationType.ROSTER_SYNC_COMPLETED: NotificationCategory.REPORTS,
    NotificationType.ROSTER_SYNC_NEEDS_ATTENTION: NotificationCategory.REPORTS,
    NotificationType.INVOICE_ISSUED: NotificationCategory.BILLING,
    NotificationType.PAYMENT_CLEARED: NotificationCategory.BILLING,
    NotificationType.PAYMENT_REVERSED: NotificationCategory.BILLING,
    NotificationType.SSO_NEEDS_ATTENTION: NotificationCategory.ACCOUNT,
    NotificationType.LESSON_ASSIGNED: NotificationCategory.ASSIGNMENTS,
    NotificationType.REVIEW_DUE: NotificationCategory.ASSIGNMENTS,
    NotificationType.TEACHER_REPLIED: NotificationCategory.MESSAGES,
    # Not mutable in practice, but it belongs to a category so the settings
    # screen can describe it rather than show an uncategorised row.
    NotificationType.SIGN_IN_CHANGED: NotificationCategory.ACCOUNT,
    NotificationType.SAFEGUARDING_FLAG: NotificationCategory.SAFEGUARDING,
}


#: S99 (AO-204): the switches each kind of account's settings screen shows,
#: in the order it shows them. A child is never offered a switch for
#: something nothing sends them; an administrator's screen has billing and
#: consent, a teacher's does not.
NOTIFICATION_CATEGORIES_BY_SCOPE: dict[str, tuple[NotificationCategory, ...]] = {
    "student": (
        NotificationCategory.ASSIGNMENTS,
        NotificationCategory.MESSAGES,
        NotificationCategory.ACCOUNT,
    ),
    "teacher": (
        NotificationCategory.ATTENTION,
        NotificationCategory.WEEKLY_SUMMARY,
        NotificationCategory.MESSAGES,
        NotificationCategory.SAFEGUARDING,
        NotificationCategory.ACCOUNT,
    ),
    #: S101: a parent's screen. School updates first: it is the one a parent
    #: is most likely to want to change.
    "parent": (
        NotificationCategory.SCHOOL_UPDATES,
        NotificationCategory.REPORTS,
        NotificationCategory.CONSENT,
        NotificationCategory.ACCOUNT,
    ),
    "admin": (
        NotificationCategory.CONSENT,
        NotificationCategory.BILLING,
        NotificationCategory.REPORTS,
        NotificationCategory.ATTENTION,
        NotificationCategory.MESSAGES,
        NotificationCategory.SAFEGUARDING,
        NotificationCategory.ACCOUNT,
    ),
}


def notification_scope(role: str) -> str:
    """Which settings screen a role sees: student, teacher, parent or admin."""

    if role == "student":
        return "student"
    if role == "teacher":
        return "teacher"
    if role == "parent_guardian":
        return "parent"
    return "admin"


@dataclass(frozen=True, slots=True)
class StudentNotificationShape:
    """Where a child's notification sends them, and what it says. Ask B62.

    Declared rather than confirmed, because nothing raises these four yet and
    a promise about a value nobody produces is worth nothing. This is the
    guarantee instead: whatever eventually raises one takes its path and its
    title from here, so it cannot invent a target the student app has no
    route for - which would render as a row with no link.

    ``navigates_to`` is a prefix. A producer appends an id where one applies.
    Titles are frame 28's words.
    """

    navigates_to: str
    title: str


#: One per student type, and a test refuses to pass while any is missing.
STUDENT_NOTIFICATION_SHAPES: dict[str, StudentNotificationShape] = {
    "lesson_assigned": StudentNotificationShape(
        "/student/lessons", "A new lesson is ready for you"
    ),
    "review_due": StudentNotificationShape("/student/progress", "Time to go over something again"),
    "teacher_replied": StudentNotificationShape("/student/connect", "{teacher} sent you a message"),
    "sign_in_changed": StudentNotificationShape("/student/profile", "Your PIN has changed"),
}

#: The types a child can be sent. Everything else addresses an adult, and a
#: notification leaving this set for a student recipient is a bug.
STUDENT_NOTIFICATION_TYPES: frozenset[NotificationType] = frozenset(
    {
        NotificationType.LESSON_ASSIGNED,
        NotificationType.REVIEW_DUE,
        NotificationType.TEACHER_REPLIED,
        NotificationType.SIGN_IN_CHANGED,
    }
)


def notification_category(
    notification_type: NotificationType | str | None,
) -> NotificationCategory | None:
    """The category a notification belongs to, or None if it belongs to none.

    None is a real answer, not a failure: a notification of a kind this mapping
    does not know cannot be muted by any switch the settings screen offers, and
    saying so is more useful than picking a category it does not belong to.
    """

    if notification_type is None:
        return None
    try:
        key = NotificationType(notification_type)
    except ValueError:
        return None
    return NOTIFICATION_CATEGORY_BY_TYPE.get(key)


class MessageRecipientType(StrEnum):
    """Whether a thread addresses one student or a whole class."""

    STUDENT = "student"
    CLASS = "class"


class ClassSource(StrEnum):
    """How a class came to exist."""

    MANUAL = "manual"
    ROSTER_SYNC = "roster_sync"


class InvitationDeliveryStatus(StrEnum):
    """Whether an invitation email actually went out.

    ``email_not_configured`` is deliberately distinct from ``sent``: the
    invitation exists and its link is valid, but nobody was emailed, so the
    caller has to deliver it another way.
    """

    NOT_REQUESTED = "not_requested"
    SENT = "sent"
    EMAIL_NOT_CONFIGURED = "email_not_configured"


# The mapping above was also re-applied here with .update(), a copy of the
# same twelve staff types minus the four a child can receive. Being second,
# it won: editing the declaration had no effect on what the product did,
# which is how a category fix can look applied and change nothing. The
# declaration is a strict superset of what this block set, so it is the only
# one left.

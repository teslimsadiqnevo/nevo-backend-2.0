"""What a teacher is told when a lesson could not be prepared.

Two doors into the same pipeline both recorded a failure, and both recorded
only what the driver or the provider said. On the staged route that went out
as ``error``; on the content route it went out as ``failureReason``, a name
that promises prose and delivered a stack trace's first line. A console
rendered one of them to teachers verbatim, which is how a school owner came
to read a Postgres error.

So the raw text stays, named for what it is and kept for us to report with,
and the sentence a teacher reads is worked out here. Both doors use this one,
because a lesson failing the same way on two routes should not say two
different things.
"""

from __future__ import annotations

import re
from enum import StrEnum
from uuid import uuid4


class UploadReasonCode(StrEnum):
    FILE_TOO_LARGE = "file_too_large"
    UNSUPPORTED_FILE_TYPE = "unsupported_file_type"
    UNREADABLE_FILE = "unreadable_file"
    NO_READABLE_TEXT = "no_readable_text"
    PREPARATION_TIMEOUT = "preparation_timeout"
    SERVICE_BUSY = "service_busy"
    SAVE_FAILED = "save_failed"
    OUTPUT_LIMIT = "output_limit"
    PARTIAL_READING = "partial_reading"
    #: The lesson's own text was refused. Its own state, so the app can say a
    #: safety check held the file back rather than showing a failed or empty
    #: upload. Carries no rule and no trigger: the teacher is told that a
    #: check fired, never which one or what in her file matched it.
    SAFETY_HELD = "safety_held"
    #: Held at the very first check, the one that reads the teacher's own
    #: file (phase lesson_source). safety_held is then left for a hold
    #: partway, where her file passed and Nevo's generated content was
    #: refused - our problem, not hers. One code for both showed one banner
    #: and read as "your file was rejected". S43 / SCRUM-354, 1 December.
    SAFETY_HELD_AT_SOURCE = "safety_held_at_source"
    #: The check could not run. A different thing to tell her, because trying
    #: again shortly will work, where a refusal will refuse again.
    SAFETY_CHECK_UNAVAILABLE = "safety_check_unavailable"
    UNCLASSIFIABLE_QUESTION = "unclassifiable_question"
    UNKNOWN = "unknown"


#: How SafetyBlocked spells a hold at the first check in its message, which
#: is all an upload keeps of it ("SafetyBlocked: content safety blocked
#: lesson_source: ...").
_SOURCE_HOLD = "content safety blocked lesson_source"


def _matches(text: str, marker: str) -> bool:
    if marker.isdecimal():
        return re.search(r"\b" + re.escape(marker) + r"\b", text) is not None
    return marker in text


def failure_code(error: BaseException | str) -> UploadReasonCode:
    text = (
        f"{error.__class__.__name__} {error}" if isinstance(error, BaseException) else str(error)
    ).casefold()
    rules = (
        # Before the others, because a safety message can contain words that
        # a later rule would match on and mislabel.
        (
            UploadReasonCode.SAFETY_CHECK_UNAVAILABLE,
            ("safetyunavailable", "safety_check_unavailable"),
        ),
        (UploadReasonCode.SAFETY_HELD_AT_SOURCE, (_SOURCE_HOLD,)),
        (
            UploadReasonCode.SAFETY_HELD,
            ("content safety blocked", "safetyblocked", "content_safety_blocked"),
        ),
        (
            UploadReasonCode.UNCLASSIFIABLE_QUESTION,
            (
                "unclassifiablequestionerror",
                "unclassifiable question",
                "unmarkable choice question",
                "unsupported question type",
                "question correction",
            ),
        ),
        (UploadReasonCode.FILE_TOO_LARGE, ("exceeds 50 mb", "file_too_large")),
        (UploadReasonCode.UNSUPPORTED_FILE_TYPE, ("upload a txt", "unsupported file")),
        (
            UploadReasonCode.UNREADABLE_FILE,
            ("could not read", "badzipfile", "not a zip", "invalid pdf"),
        ),
        (UploadReasonCode.NO_READABLE_TEXT, ("no readable", "no text", "empty", "no lesson text")),
        (
            UploadReasonCode.PREPARATION_TIMEOUT,
            ("timeout", "timed out", "readtimeout", "lessontoolongerror"),
        ),
        (UploadReasonCode.SERVICE_BUSY, ("rate limit", "429", "too many requests")),
        (
            UploadReasonCode.SAVE_FAILED,
            ("does not exist", "undefinedcolumn", "undefinedtable", "relation", "value too long"),
        ),
        (UploadReasonCode.OUTPUT_LIMIT, ("max_tokens", "token limit", "truncated")),
    )
    for code, markers in rules:
        if any(_matches(text, marker) for marker in markers):
            return code
    return UploadReasonCode.UNKNOWN


#: Every sentence that asks a teacher to get in touch says how (S70, Lydia's
#: 10 Nov rule; her 11 Nov words): Share feedback in the sidebar, quoting
#: the reference.
#:
#: When we cannot say anything specific. Deliberately not a paraphrase of the
#: exception: a guess dressed as a diagnosis sends a teacher to fix the wrong
#: thing, and saying plainly that we do not know is more use than that.
GENERIC_FAILURE = (
    "Nevo could not finish preparing this lesson. Nothing you did caused it. "
    "Try uploading it again. If it happens again, use Share feedback in the sidebar "
    "and quote the reference below."
)

#: A small closed list, and it stays small. Every entry earns its place by
#: naming something a teacher can actually do next.
FAILURE_REASONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (_SOURCE_HOLD,),
        "Our safety check held this file back, so the lesson has not been "
        "prepared. If the material is ordinary classroom content, use Share "
        "feedback in the sidebar and quote the reference below, and we will look "
        "at the check rather than at your material.",
    ),
    (
        ("content safety blocked", "safetyblocked", "content_safety_blocked"),
        "Your file was not the problem. Our safety check held the lesson Nevo "
        "prepared from it, so it has not been finished. Use Share feedback in the "
        "sidebar and quote the reference below, and we will look at the check.",
    ),
    (
        ("safetyunavailable", "safety_check_unavailable"),
        "Our safety check could not run, so the lesson has not been prepared. "
        "Nothing is wrong with your file - please try again shortly.",
    ),
    (
        (
            "unclassifiablequestionerror",
            "unclassifiable question",
            "unmarkable choice question",
            "unsupported question type",
            "question correction",
        ),
        "A question could not be prepared with a usable answer. The lesson has not been "
        "published. Please retry preparation. If it happens again, use Share feedback "
        "in the sidebar and quote the reference below.",
    ),
    (
        ("no readable", "no text", "empty", "no lesson text"),
        "We could not find any lesson text in that file. If it is a scan, a "
        "version with selectable text will work better.",
    ),
    (
        ("timeout", "timed out", "readtimeout", "lessontoolongerror"),
        "Preparing this lesson took longer than we allow. It is usually a very "
        "long document - splitting it into separate lessons will get through.",
    ),
    (
        ("rate limit", "429", "too many requests"),
        "Nevo is busy preparing other lessons right now. Try this one again in a few minutes.",
    ),
    (
        ("does not exist", "undefinedcolumn", "undefinedtable", "relation", "value too long"),
        "Nevo could not save this lesson. This is a fault at our end and not "
        "anything about your file - we have been told, and the reference below "
        "finds it.",
    ),
)


def failure_reason(error: BaseException | str) -> str:
    """A sentence a teacher can act on, or an honest generic one."""

    label = getattr(error, "question_label", None)
    if not label:
        match = re.search(r'Question: "([^"\n]{1,160})"', str(error))
        label = match.group(1) if match else None
    if label:
        return (
            f'The question "{label}" has no usable marking rule. '
            "The lesson has not been published. Please correct this question and upload again."
        )
    text = (
        f"{error.__class__.__name__} {error}" if isinstance(error, BaseException) else str(error)
    ).casefold()
    for markers, sentence in FAILURE_REASONS:
        if any(_matches(text, marker) for marker in markers):
            return sentence
    return GENERIC_FAILURE


_QUOTE_REFERENCE = (" and quote the reference below", "and quote the reference below")


def for_reply(reason: str | None, incident_id: str | None) -> str | None:
    """S134: the failure sentence as sent beside its reference, or without one.

    The screen draws "Reference {code}" only when the reply carries an
    incident id, so a sentence asking for "the reference below" with none
    there promises something the teacher cannot find. Every failure written
    today has one; this covers any that does not.
    """

    if reason is None or incident_id:
        return reason
    for phrase in _QUOTE_REFERENCE:
        reason = reason.replace(phrase, "")
    return reason.replace(
        " - we have been told, and the reference below finds it.", " - we have been told."
    )


def new_incident() -> str:
    """The reference a failure is quoted by.

    The same twelve hex characters an unhandled 500 carries, so a teacher
    quoting one does not have to know which kind of failure they met.
    """

    return uuid4().hex[:12]

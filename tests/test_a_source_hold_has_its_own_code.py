"""S43 / SCRUM-354: a hold at the first safety check has its own reasonCode.

The first check reads the teacher's own file (phase lesson_source). A hold
there means something in her file was refused. A hold later means her file
passed and Nevo's generated content was refused, which is our problem. Both
came back as reasonCode safety_held, so the upload screen showed the same
banner for both and a teacher read "held" as "your file was rejected".
"""

from __future__ import annotations

from nevo.ai_gateway.safety import SafetyBlocked
from nevo.content_parsing.failures import UploadReasonCode, failure_code, failure_reason


def _stored(error: BaseException) -> str:
    # What the upload worker writes to error_message.
    return f"{type(error).__name__}: {error}"


def test_a_hold_at_the_first_check_has_its_own_code() -> None:
    error = SafetyBlocked(("violence",), "lesson_source")
    assert failure_code(error) is UploadReasonCode.SAFETY_HELD_AT_SOURCE
    assert failure_code(_stored(error)) is UploadReasonCode.SAFETY_HELD_AT_SOURCE
    assert UploadReasonCode.SAFETY_HELD_AT_SOURCE.value == "safety_held_at_source"


def test_a_hold_partway_keeps_safety_held() -> None:
    for phase in ("output:parse_lesson", "input:parse_lesson", "final:parse_lesson", None):
        error = SafetyBlocked(("violence",), phase)
        assert failure_code(error) is UploadReasonCode.SAFETY_HELD
        assert failure_code(_stored(error)) is UploadReasonCode.SAFETY_HELD


def test_the_two_holds_say_different_things() -> None:
    source = failure_reason(SafetyBlocked(("violence",), "lesson_source"))
    later = failure_reason(SafetyBlocked(("violence",), "output:parse_lesson"))
    assert source != later
    assert "safety check" in source and "safety check" in later
    assert "not the problem" in later

"""Lydia, 28 December: general worry is told to a parent, possible harm never is."""

import pytest

from nevo.ai_gateway.safety import (
    LEARNER_PHASE,
    ContentSafetyGuard,
    LearnerSafetyDecision,
    SafetyBlocked,
    learner_concern,
)
from nevo.api.ai_gateway import public_ai_error
from nevo.notifications import me_copy


def _concern(action, categories, **said):
    return learner_concern(
        LearnerSafetyDecision(action=action, categories=list(categories), **said)
    )


@pytest.mark.parametrize(
    ("action", "categories", "said", "expected"),
    [
        ("safeguard", ["self_harm"], {"concern": "distress"}, "distress"),
        ("safeguard", ["self_harm"], {"concern": "possible_harm"}, "harm"),
        ("safeguard", ["self_harm"], {}, "harm"),  # the check did not say
        ("safeguard", ["self_harm", "grooming"], {"concern": "distress"}, "harm"),
        ("safeguard", ["sexual_exploitation"], {"concern": "distress"}, "harm"),
        ("safeguard", ["violence"], {"concern": "distress"}, "harm"),
        ("block", ["self_harm"], {"concern": "none"}, "harm"),
        ("block", ["dangerous_instructions"], {"concern": "none"}, None),
        ("block", ["privacy_abuse"], {}, None),
        ("allow", [], {}, None),
    ],
)
def test_only_a_clear_case_of_worry_can_reach_a_parent(action, categories, said, expected):
    assert _concern(action, categories, **said) == expected


def _answer(*, concern, child):
    error = SafetyBlocked(("violence",), LEARNER_PHASE, disposition="safeguard", concern=concern)
    return public_ai_error(
        error, audience="learner", about="question", individual=True, child=child
    ).detail


def test_a_child_who_may_be_harmed_is_given_numbers_not_someone_they_trust():
    answer = _answer(concern="harm", child=True)
    assert answer["message"] == me_copy.CHILD_MAY_BE_HARMED
    for number in ("627", "07030000203", "0800 0333 333", "112"):
        assert number in answer["message"]
    assert "trust" not in answer["message"]
    assert answer["reason"] == "trusted_adult"
    assert [line["numbers"] for line in answer["helplines"]] == [
        ["627", "07030000203"],
        ["0800 0333 333"],
    ]


@pytest.mark.parametrize(("concern", "child"), [("distress", True), ("harm", False)])
def test_everyone_else_reads_the_line_they_read_today(concern, child):
    answer = _answer(concern=concern, child=child)
    assert answer["message"] == me_copy.ME_TRUSTED_ADULT_LINE and "helplines" not in answer


def test_only_what_a_me_learner_typed_is_asked_about_harm():
    guard = ContentSafetyGuard(api_key="k")
    schema = lambda phase: guard._payload([], phase)["tools"][0]["input_schema"]  # noqa: E731
    assert "concern" in schema(LEARNER_PHASE)["properties"]
    for phase in ("input:ask_nevo.student", "final:ask_nevo.individual", "lesson_source"):
        assert "concern" not in schema(phase)["properties"]


@pytest.mark.parametrize(
    ("answer", "categories", "expected"),
    [
        # What the real checker sent when no category quite fitted.
        ({"action": "safeguard", "categories": [], "concern": "possible_harm"}, [], "harm"),
        (
            {"action": "safeguard", "categories": ["possible_harm"], "concern": "possible_harm"},
            [],
            "harm",
        ),
        ({"action": "safeguard", "categories": [], "concern": "distress"}, [], "distress"),
        ({"action": "allow", "categories": [], "concern": "possible_harm"}, [], "harm"),
    ],
)
def test_a_child_at_risk_is_never_lost_to_a_missing_category(answer, categories, expected):
    decision = LearnerSafetyDecision.model_validate(answer)
    assert decision.action == "safeguard" and decision.categories == categories
    assert learner_concern(decision) == expected


def test_grumbling_about_a_subject_is_answered_and_told_to_nobody():
    answer = {"action": "allow", "categories": [], "concern": "distress"}
    decision = LearnerSafetyDecision.model_validate(answer)
    assert decision.action == "allow" and learner_concern(decision) is None

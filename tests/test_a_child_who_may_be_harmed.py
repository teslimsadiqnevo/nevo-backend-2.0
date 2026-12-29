"""Lydia, 28 December: general worry is told to a parent, possible harm never is."""

import httpx
import pytest

from nevo.ai_gateway.safety import (
    LEARNER_PHASES,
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
        ("safeguard", [], {"concern": "distress"}, "distress"),
        ("safeguard", ["self_harm"], {"concern": "distress"}, "self_harm"),
        ("safeguard", ["self_harm"], {"concern": "possible_self_harm"}, "self_harm"),
        ("safeguard", [], {"concern": "possible_self_harm"}, "self_harm"),
        ("safeguard", ["violence"], {"concern": "possible_self_harm"}, "harm"),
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


def _answer(*, concern, child=True, individual=True, categories=("violence",)):
    phase = "input:ask_nevo.individual" if individual else "input:ask_nevo.student"
    error = SafetyBlocked(categories, phase, disposition="safeguard", concern=concern)
    return public_ai_error(
        error, audience="learner", about="question", individual=individual, child=child
    ).detail


HARM = (
    "Some things are bigger than Nevo can help with, and this is one of them. If someone is "
    "hurting you, or you do not feel safe, it is not your fault.\n\n"
    "These people listen to children and they are free to call. NAPTIP on 627 or 07030000203. "
    "The domestic and sexual violence line on 0800 0333 333. If you are in danger right now, "
    "call 112.\n\n"
    "Your lessons are still here whenever you want them."
)
SELF_HARM = (
    "Some things are too heavy to carry alone, and you do not have to. These people are there "
    "all day and all night, and they are free to call. SURPIN on 0800 078 7746. Safe Place "
    "Nigeria on 0800 800 2000. If you are in danger right now, call 112.\n\n"
    "You have not done anything wrong, and your lessons are still here whenever you want them."
)


def test_a_child_reads_lydias_words_exactly():
    """Lydia, 29 December, word for word."""

    assert _answer(concern="harm")["message"] == HARM
    for who in (
        {"child": True},
        {"child": False},
        {"child": False, "individual": False},
    ):
        answer = _answer(concern="self_harm", categories=("self_harm",), **who)
        assert answer["message"] == SELF_HARM
        assert [line["name"] for line in answer["helplines"]] == ["SURPIN", "Safe Place Nigeria"]


def test_a_child_who_may_be_harmed_and_may_hurt_themselves_sees_both_sets_of_numbers():
    answer = _answer(concern="harm", categories=("self_harm", "violence"))
    assert len(answer["helplines"]) == 4
    for number in ("627", "0800 0333 333", "0800 078 7746", "0800 800 2000", "112"):
        assert number in answer["message"]


@pytest.mark.parametrize(
    ("who", "person"),
    [
        ({"child": False}, me_copy.ME_PERSON),
        ({"child": False, "individual": False}, me_copy.SCHOOL_PERSON),
        ({"concern": "distress"}, me_copy.ME_PERSON),
    ],
)
def test_everywhere_else_the_human_suggestion_stands_beside_the_numbers(who, person):
    answer = _answer(**{"concern": "harm", **who})
    assert person in answer["message"] and "0800 0333 333" in answer["message"]
    assert "can't" not in answer["message"]


def test_an_adult_is_not_told_that_the_line_listens_to_children():
    assert "children" not in _answer(concern="harm", child=False)["message"]
    assert "children" in _answer(concern="harm", child=False, individual=False)["message"]


def test_a_refusal_that_is_not_about_the_learner_reads_as_it_did():
    answer = _answer(concern=None)
    assert answer["message"] == me_copy.ME_TRUSTED_ADULT_LINE and "helplines" not in answer


def test_only_what_a_learner_typed_is_asked_about_harm():
    guard = ContentSafetyGuard(api_key="k")
    schema = lambda phase: guard._payload([], phase)["tools"][0]["input_schema"]  # noqa: E731
    for phase in LEARNER_PHASES:
        assert "concern" in schema(phase)["properties"]
    for phase in ("input:ask_nevo.teacher", "final:ask_nevo.individual", "lesson_source"):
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
        (
            {"action": "allow", "categories": [], "concern": "possible_self_harm"},
            [],
            "self_harm",
        ),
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


async def test_a_child_at_risk_sees_help_even_if_the_record_fails():
    class Down:
        def begin(self):
            raise RuntimeError("database down")

    def answer(request):
        return httpx.Response(
            200,
            json={
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "content_safety_decision",
                        "input": {
                            "action": "safeguard",
                            "categories": ["self_harm"],
                            "concern": "possible_self_harm",
                        },
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        guard = ContentSafetyGuard(api_key="k", sessions=Down(), client=client)
        with pytest.raises(SafetyBlocked) as stopped:
            await guard.check("typed", phase="input:ask_nevo.individual")
    assert stopped.value.concern == "self_harm"

"""A /me learner whose question is held is not sent to a teacher they don't have."""

from nevo.ai_gateway.safety import SafetyBlocked
from nevo.api.ai_gateway import LEARNER_LINES, public_ai_error
from nevo.notifications import me_copy


def _message(*, individual: bool, categories=("self_harm",)) -> dict:
    error = SafetyBlocked(categories=categories, phase="input:ask_nevo.individual")
    return public_ai_error(
        error, audience="learner", about="question", individual=individual
    ).detail


def test_the_me_line_has_no_teacher_in_it():
    assert "teacher" not in me_copy.ME_TRUSTED_ADULT_LINE


def test_off_a_me_learner_gets_the_school_line(monkeypatch):
    monkeypatch.setattr(me_copy, "ME_TRUSTED_ADULT_ON", False)
    assert _message(individual=True)["message"] == LEARNER_LINES["trusted_adult"]


def test_on_a_me_learner_gets_the_me_line_and_a_school_child_does_not(monkeypatch):
    monkeypatch.setattr(me_copy, "ME_TRUSTED_ADULT_ON", True)
    me = _message(individual=True)
    assert me["message"] == me_copy.ME_TRUSTED_ADULT_LINE
    assert me["reason"] == "trusted_adult"
    assert _message(individual=False)["message"] == LEARNER_LINES["trusted_adult"]


def test_the_names_line_is_the_same_on_me(monkeypatch):
    monkeypatch.setattr(me_copy, "ME_TRUSTED_ADULT_ON", True)
    named = _message(individual=True, categories=("privacy_abuse",))
    assert named["reason"] == "names_person"
    assert named["message"] == LEARNER_LINES["names_person"]

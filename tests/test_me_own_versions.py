"""ME-K24: on /me the safety check approves a learner's own versions.

Lydia, 10 Dec: approved automatically after the safety check, no human step.
The stamp a rewrite carries is the safety check; nothing without the current
stamp, nothing from a held section, and nothing that dropped a key term.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.lesson_contracts import depth_approved
from nevo.me.own_versions import approve_own_versions

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def _segment(**overrides):
    values = {
        "review_reasons": ["depth_variant_review_required"],
        "text_variant": {},
        "depth_variants": {
            "simplified": {
                "body": "Water moves through a skin.",
                "reviewStatus": "pending",
                "safetyPolicyVersion": POLICY_VERSION,
            },
            "expanded": {
                "body": "Osmosis is the movement of water across a membrane, from ...",
                "reviewStatus": "pending",
                "safetyPolicyVersion": POLICY_VERSION,
            },
            "model": "m",
        },
        "comprehension_checkpoints": [
            {"id": "q1", "pendingGuidedSteps": [{"id": "g1"}], "guidedStepsReviewStatus": "x"}
        ],
        "calculation_variant": {
            "steps": [{"stepId": "s1", "pendingParts": ["a", "b"], "partsReviewStatus": "p"}]
        },
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_what_the_screen_passed_is_approved_with_the_learner_as_approver() -> None:
    learner = uuid4()
    segment = _segment()

    assert approve_own_versions([segment], learner, NOW) == 4

    for key in ("simplified", "expanded"):
        item = segment.depth_variants[key]
        assert depth_approved(item), key
        assert item["reviewedBy"] == str(learner)
    check = segment.comprehension_checkpoints[0]
    assert check["guidedSteps"] == [{"id": "g1"}] and "pendingGuidedSteps" not in check
    assert check["guidedStepsReviewStatus"] == "approved"
    step = segment.calculation_variant["steps"][0]
    assert step["parts"] == ["a", "b"] and step["partsReviewStatus"] == "approved"


def test_a_stale_or_missing_safety_stamp_stays_unapproved() -> None:
    segment = _segment()
    segment.depth_variants["simplified"]["safetyPolicyVersion"] = "old"
    del segment.depth_variants["expanded"]["safetyPolicyVersion"]

    approve_own_versions([segment], uuid4(), NOW)

    assert segment.depth_variants["simplified"]["reviewStatus"] == "pending"
    assert segment.depth_variants["expanded"]["reviewStatus"] == "pending"


def test_a_held_section_keeps_everything_back() -> None:
    segment = _segment(review_reasons=["safety_hold"])

    assert approve_own_versions([segment], uuid4(), NOW) == 0
    assert segment.depth_variants["simplified"]["reviewStatus"] == "pending"
    assert "pendingGuidedSteps" in segment.comprehension_checkpoints[0]


def test_a_rewrite_that_dropped_a_key_term_stays_unapproved() -> None:
    segment = _segment(text_variant={"keyTerms": [{"term": "membrane"}]})

    approve_own_versions([segment], uuid4(), NOW)

    assert segment.depth_variants["simplified"]["reviewStatus"] == "pending"  # no "membrane"
    assert segment.depth_variants["expanded"]["reviewStatus"] == "approved"


def test_running_twice_changes_nothing_the_second_time() -> None:
    segment = _segment()
    approve_own_versions([segment], uuid4(), NOW)

    assert approve_own_versions([segment], uuid4(), NOW) == 0

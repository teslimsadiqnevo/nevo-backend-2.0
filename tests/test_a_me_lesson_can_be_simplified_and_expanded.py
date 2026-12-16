"""16 Dec: the safety stamp was dropped on save, so no /me version was ever shown."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from nevo.ai_gateway.safety import POLICY_VERSION
from nevo.api.lesson_contracts import depth_approved, depth_payloads
from nevo.content_parsing.delivery import validated_delivery
from nevo.content_parsing.depth import DepthVariants
from nevo.domain.content_parsing.entities import ParsedLessonSegment
from nevo.domain.intelligence.vocabulary import ContentModality, LessonContentType
from nevo.me.own_versions import approve_own_versions


def _segment() -> ParsedLessonSegment:
    variants = DepthVariants(
        simplified="Plants make food from light.",
        expanded="Plants make their own food from light, water and air, in their leaves.",
    )
    return ParsedLessonSegment(
        segment_key="food",
        sequence_order=1,
        content_type=LessonContentType.EXPLANATORY_TEXT,
        available_modalities=(ContentModality.TEXT,),
        title="Food",
        body="Plants make food from light, water and air.",
        depth_variants=variants.payload(model="m", source_body="Plants make food."),
    )


def test_the_stamp_survives_the_check_before_saving():
    stored = validated_delivery(_segment()).depth_variants
    assert stored["simplified"]["safetyPolicyVersion"] == POLICY_VERSION
    assert stored["expanded"]["safetyPolicyVersion"] == POLICY_VERSION


def test_a_me_learner_sees_both_versions_once_saved():
    stored = validated_delivery(_segment())
    row = SimpleNamespace(
        depth_variants=stored.depth_variants,
        text_variant=stored.text_variant,
        review_reasons=[],
        comprehension_checkpoints=[],
        calculation_variant=None,
    )
    assert approve_own_versions([row], uuid4(), datetime.now(UTC)) == 2
    assert depth_approved(row.depth_variants["simplified"])
    shown = depth_payloads(row.depth_variants, row.text_variant, for_student=True)
    assert shown["simplified"]["body"] and shown["expanded"]["body"]


def test_an_unstamped_version_is_still_never_approved():
    stored = validated_delivery(_segment()).depth_variants
    del stored["simplified"]["safetyPolicyVersion"]
    row = SimpleNamespace(
        depth_variants=stored,
        text_variant=None,
        review_reasons=[],
        comprehension_checkpoints=[],
        calculation_variant=None,
    )
    approve_own_versions([row], uuid4(), datetime.now(UTC))
    assert not depth_approved(row.depth_variants["simplified"])

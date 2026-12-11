"""Versions of a /me learner's own lesson are approved by the safety check (ME-K24).

Lydia, 10 Dec: "Simpler and longer versions are approved automatically on /me
after the safety check, with no human step." In a school a teacher approves
them because the teacher answers for what reaches a child in their care. On
/me the learner uploaded the material and is the only person who sees it, so
an approval would protect nobody, and a /me account could never give one:
the versions were written and then never shown.

What counts as the safety check is the stamp each version already carries.
A rewrite is generated through the gateway's safety screen and stamped with
the policy it passed (``safetyPolicyVersion``); the readers already refuse
anything without the current stamp, so approving here can never release a
version the screen did not pass. A section the screen held keeps its
versions unapproved, and so does a rewrite that dropped a key term, which
the readers refuse anyway.

Covered, the same as a teacher's click would:
- simpler and longer text (``depthVariants.simplified`` and ``.expanded``);
- guided steps on a check (``pendingGuidedSteps``);
- the parts a calculation step was split into (``pendingParts``).

The learner is recorded as the approver, so ``reviewedBy`` stays a real
person and the record says who stood behind it: the author, after the screen.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from nevo.ai_gateway.safety import POLICY_VERSION

#: A section the safety screen held: never approve anything written from it.
_HELD = {"safety_hold"}


def approve_own_versions(segments: Iterable[Any], learner_id: UUID, now: datetime) -> int:
    """Approve what the screen passed on every section; how many were approved.

    ``segments`` are LessonSegment rows. Each changed JSON column is assigned
    a new value, never mutated in place, so SQLAlchemy writes it.
    """

    from nevo.api import lesson_contracts

    # Untyped in lesson_contracts; named here with its real shape.
    retains_key_terms: Callable[[Any, Any], bool] = lesson_contracts.depth_retains_key_terms
    approved = 0
    for segment in segments:
        if _HELD & set(segment.review_reasons or ()):
            continue
        variants = dict(segment.depth_variants or {})
        changed = False
        for key in ("simplified", "expanded"):
            item = variants.get(key)
            if (
                isinstance(item, dict)
                and item.get("body")
                and item.get("reviewStatus") != "approved"
                and item.get("safetyPolicyVersion") == POLICY_VERSION
                and retains_key_terms(item, segment.text_variant)
            ):
                variants[key] = {
                    **item,
                    "reviewStatus": "approved",
                    "reviewedBy": str(learner_id),
                    "reviewedAt": now.isoformat(),
                }
                changed = True
                approved += 1
        if changed:
            segment.depth_variants = variants

        checks = [dict(check) for check in segment.comprehension_checkpoints or []]
        checks_changed = False
        for check in checks:
            pending = check.pop("pendingGuidedSteps", None)
            if pending:
                check["guidedSteps"] = pending
                check["guidedStepsReviewStatus"] = "approved"
                checks_changed = True
                approved += 1
            elif check.get("guidedSteps") and check.get("guidedStepsReviewStatus") == (
                "pending_review"
            ):
                check["guidedStepsReviewStatus"] = "approved"
                checks_changed = True
                approved += 1
        if checks_changed:
            segment.comprehension_checkpoints = checks

        calculation = segment.calculation_variant
        if isinstance(calculation, dict) and calculation.get("steps"):
            steps = []
            steps_changed = False
            for raw in calculation["steps"]:
                step = dict(raw)
                parts = step.pop("pendingParts", None)
                if parts:
                    step["parts"] = parts
                    step["partsReviewStatus"] = "approved"
                    steps_changed = True
                    approved += 1
                steps.append(step)
            if steps_changed:
                segment.calculation_variant = {**calculation, "steps": steps}
    return approved

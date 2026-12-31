"""The same section in another format, offered when its check is got wrong.

An offer and never a switch: the learner takes it or leaves it, and the check
is there to answer either way. It goes with the first wrong answer; the second
brings the hint. The comprehension gate, where it is on, makes this offer
itself while it holds the lesson, so this is for a lesson that is not held.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nevo.domain.intelligence.entities import RuntimeSignals
from nevo.domain.intelligence.vocabulary import LessonContentType
from nevo.intelligence.adaptation import (
    MAX_MODALITY_SHIFTS_PER_SESSION,
    _modality_constraints_allow,
)
from nevo.intelligence.format_memory import FORMATS, section_format

LABELS = {
    "text": "Try it as text",
    "audio": "Try it as audio",
    "visual": "Try it as a picture",
}


def format_to_offer(
    delivery: Mapping[str, Any],
    segment: Any,
    offered: list[str],
    signals: RuntimeSignals,
    question_id: str,
) -> str | None:
    """The format to offer after this wrong answer, or None.

    Once a section, three a sitting, not in two sections running, never one
    they turned down, and none after they have turned down two.
    """
    if segment.content_type == LessonContentType.CALCULATION:
        return None
    made = delivery.get("formatOffers") or {}
    if str(segment.id) in made or len(made) >= MAX_MODALITY_SHIFTS_PER_SESSION:
        return None
    if not _modality_constraints_allow(signals):
        return None
    state = (delivery.get("reteaching") or {}).get(str(segment.id)) or {}
    if state.get("questionId") != question_id or state.get("misses") != 1:
        return None
    current = section_format(delivery, segment.id, offered)
    if current is None:
        return None
    return next(
        (
            fmt
            for fmt in offered
            if fmt in FORMATS and fmt != current and fmt not in signals.declined_modalities
        ),
        None,
    )


def settled(
    delivery: Mapping[str, Any],
    segment: Any,
    offered: list[str],
    signals: RuntimeSignals,
    suggested: str | None,
) -> bool:
    """Whether the offer on screen was taken or turned down, so it is not repeated."""
    return (
        suggested not in offered
        or suggested in signals.declined_modalities
        or section_format(delivery, segment.id, offered) == suggested
    )

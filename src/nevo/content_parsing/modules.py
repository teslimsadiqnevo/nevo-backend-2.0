from collections.abc import Sequence
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5


@dataclass(frozen=True)
class DeliveryModule:
    id: object
    title: str
    sequence_order: int
    segment_ids: list[str]
    recap: str | None = None
    preview: str | None = None


#: Below this many sections a lesson is not split into modules (S69).
MIN_SEGMENTS_FOR_MODULES = 6


def no_modules_reason(segment_count: int, modules: Sequence[object]) -> str | None:
    """Why the module step proposed none (S69, Lydia's L128 f).

    "short": fewer sections than a module split needs, so the screen can say
    the lesson is short without restating a rule the reply never states.
    "not_proposed": long enough, but none came back. None when there are
    modules.
    """

    if modules:
        return None
    return "short" if segment_count < MIN_SEGMENTS_FOR_MODULES else "not_proposed"


def delivery_modules(lesson_id: UUID, segments, modules):
    """Legacy lessons get the same complete module contract without data mutation."""
    available = {value for segment in segments for value in (str(segment.id), segment.segment_key)}
    used = [str(value) for module in modules for value in module.segment_ids]
    if modules and len(used) == len(set(used)) and all(value in available for value in used):
        covered = {
            segment.id
            for segment in segments
            if str(segment.id) in used or segment.segment_key in used
        }
        if len(covered) == len(segments):
            return modules
    if len(segments) < MIN_SEGMENTS_FOR_MODULES:
        return []
    return [
        DeliveryModule(
            id=uuid5(NAMESPACE_URL, f"nevo:{lesson_id}:module:{segments[index].segment_key}"),
            title=segments[index].title or "Exploring this idea",
            sequence_order=index // 3 + 1,
            segment_ids=[segment.segment_key for segment in segments[index : index + 3]],
        )
        for index in range(0, len(segments), 3)
    ]

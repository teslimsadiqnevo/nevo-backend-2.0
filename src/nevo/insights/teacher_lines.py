"""Teacher-facing lines the engine writes (S106, S110).

Drafts, waiting on Lydia's wording. Every line here is new copy, so it ships
behind TEACHER_LINES_ON, which stays off: off, every field these feed is
null and the frames keep what they draw today (status words for a sitting,
no "Good to know" card). Turning it on is a one-line change once she has
approved or rewritten the drafts below.
"""

from __future__ import annotations

from collections.abc import Sequence

TEACHER_LINES_ON = False

#: Drafts for Lydia. {concepts} is a list such as "fractions and ratio".
DRAFT_SITTING_WORKED_ON = "Worked on {concepts}."
DRAFT_SITTING_COME_BACK = "Worked on {concepts}; {again} needs another look."
DRAFT_GOOD_TO_KNOW_REVISIT = "{count} children have {concept} to come back to this week."


def _join(names: Sequence[str]) -> str:
    names = list(dict.fromkeys(name for name in names if name))
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def sitting_note(worked_on: Sequence[str], come_back_to: Sequence[str]) -> str | None:
    """S106: one line about a sitting, from its check-in. Null keeps the
    status words."""

    if not TEACHER_LINES_ON or not worked_on:
        return None
    if come_back_to:
        return DRAFT_SITTING_COME_BACK.format(concepts=_join(worked_on), again=_join(come_back_to))
    return DRAFT_SITTING_WORKED_ON.format(concepts=_join(worked_on))


def good_to_know(revisits: dict[str, int]) -> str | None:
    """S110: the single most shared thing to come back to across a teacher's
    classes, when at least three children share it. Null means no card."""

    if not TEACHER_LINES_ON or not revisits:
        return None
    concept, count = max(revisits.items(), key=lambda item: (item[1], item[0]))
    if count < 3:
        return None
    return DRAFT_GOOD_TO_KNOW_REVISIT.format(count=count, concept=concept)

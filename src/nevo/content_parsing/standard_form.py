# ruff: noqa: RUF001
"""Standard-form answers, asked for in parts a learner can type (S220).

The keypad types digits, so a step answered 3.01 x 10^23 could not be
answered: the model sends it as 3.01e+23, or as text with a raised power.
On 31 Dec a lesson's iron question asked a learner for exactly that. Such a
step now becomes two, the number in front and then the power of ten. When the
step before already asked for the number in front, only the power is asked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

_RAISED = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
_LOWERED = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺−", "0123456789-+-")
_NUMBER = (
    r"(?:(?P<front>[-−]?\d+(?:\.\d+)?)\s*[x×*·]\s*)?10\s*"
    r"(?:(?:\^|\*\*)\s*[({]?\s*(?P<power>[-−+]?\d+)\s*[)}]?|(?P<raised>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))"
    r"|(?P<efront>[-−]?\d+(?:\.\d+)?)[eE](?P<epower>[-+]?\d+)"
)
_INSIDE = re.compile(rf"(?<![\d.])(?:{_NUMBER})")
_WHOLE = re.compile(rf"(?:{_NUMBER})")
_MENTIONED = re.compile(r"standard form|scientific notation|10\s*(?:\^|\*\*|[⁻⁰¹²³⁴⁵⁶⁷⁸⁹])", re.I)

#: Smaller powers than this are written in standard form even when the lesson
#: does not mention it; 0.00005 is still an ordinary decimal to type.
SMALLEST_DECIMAL_POWER = -6
#: Whole numbers from here up are long rows of noughts.
LONG_WHOLE_NUMBER = 10**15


@dataclass(frozen=True)
class StandardForm:
    front: Decimal
    power: int

    def __str__(self) -> str:
        return f"{self.front} × 10{str(self.power).translate(_RAISED)}"


def _from_match(match: re.Match[str]) -> StandardForm:
    front = match["efront"] or match["front"] or "1"
    power = match["epower"] or match["power"] or match["raised"]
    return StandardForm(Decimal(front.translate(_LOWERED)), int(power.translate(_LOWERED)))


def read(value: object) -> StandardForm | None:
    """The value in standard form, when that is how it is written or stored."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        digits = str(abs(value)).rstrip("0")
        if abs(value) < LONG_WHOLE_NUMBER or len(digits) > 6:
            return None
        power = len(str(abs(value))) - 1
        return StandardForm(Decimal(value).scaleb(-power).normalize(), power)
    if not isinstance(value, float | str):
        return None
    match = _WHOLE.fullmatch(str(value).strip())
    return _from_match(match) if match else None


def written(value: object, context: str = "") -> object:
    """A stored float as a person writes it: 0.00005, not 5e-05."""

    found = read(value)
    if found is None:
        return value
    if (
        isinstance(value, float)
        and SMALLEST_DECIMAL_POWER <= found.power < 0
        and not _MENTIONED.search(context)
    ):
        return format(Decimal(str(value)), "f")
    return found


def _plain(number: Decimal) -> int | float:
    return int(number) if number == number.to_integral_value() else float(number)


def _hidden(text: object, answer: StandardForm) -> str:
    """The question without its own answer written in it."""

    return _INSIDE.sub(
        lambda match: "?" if _from_match(match) == answer else match[0], str(text or "")
    ).strip()


def _is_typed(step: dict[str, Any]) -> bool:
    kind = step.get("expectedInput")
    return step.get("input") not in {"tap", "choice"} and (
        kind == "numeric" or (kind == "text" and not step.get("options"))
    )


def _same(value: object, number: Decimal) -> bool:
    try:
        return Decimal(str(value).strip()) == number
    except ArithmeticError:
        return False


def typeable_steps(steps: list[Any]) -> tuple[list[Any], str]:
    """The steps with each standard-form answer asked for in parts.

    Also returns the last step's own answer when that was in standard form,
    since after the split the last step asks only for its power.
    """

    result: list[Any] = []
    last = ""
    for index, step in enumerate(steps, start=1):
        last = ""
        if not isinstance(step, dict) or not _is_typed(step):
            result.append(step)
            continue
        context = " ".join(str(step.get(name) or "") for name in ("prompt", "equationState"))
        answer = written(step.get("answer"), context)
        if not isinstance(answer, StandardForm):
            result.append({**step, "answer": answer})
            continue
        last = str(answer)
        step_id = str(step.get("stepId") or f"step-{index}")
        prompt, hint = _hidden(step.get("prompt"), answer), _hidden(step.get("hint"), answer)
        # What described the whole answer does not describe either part.
        base = {
            name: value
            for name, value in step.items()
            if name
            not in {"accepted", "requiredCharacters", "highlights", "working", "layout", "targets"}
        }
        only_power = _WHOLE.fullmatch(str(step.get("answer")).strip())
        bare = only_power is not None and not (only_power["front"] or only_power["efront"])
        before = result[-1] if result and isinstance(result[-1], dict) else {}
        if bare:
            ask = f"{prompt} Type only the power of ten."
        else:
            ask = f"The number in front is {answer.front}. What power of ten goes with it?"
            if not _same(before.get("answer"), answer.front):
                front = {
                    **base,
                    "stepId": f"{step_id}-front",
                    "prompt": f"{prompt} Type only the number in front of × 10.",
                    "hint": hint,
                    "answer": _plain(answer.front),
                    "unit": None,
                    "resultTargetId": f"{step_id}-front-result",
                    "equationState": f"{answer.front} × 10^?",
                    "assembles": f"{answer.front} × 10^?",
                    "confirmationText": f"The number in front is {answer.front}.",
                }
                result.append(front)
        result.append(
            {**base, "stepId": step_id, "prompt": ask, "hint": hint, "answer": answer.power}
            | {"unit": None}
        )
    if len(result) != len(steps):
        result = [
            {name: value for name, value in step.items() if name != "stepNumber"}
            if isinstance(step, dict)
            else step
            for step in result
        ]
    return result, last

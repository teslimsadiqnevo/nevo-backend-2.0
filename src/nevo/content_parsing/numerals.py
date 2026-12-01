"""The numbers in a piece of lesson text, as data. S47.

Numerical support draws a quantity before a numeral. Finding the numerals is
done here, once, so every screen (and the offline package) agrees on what a
number is and where it sits.

A numeral is a run of digits, with thousands commas and one decimal point
allowed, that is not part of a word ("H2O", "CO2" are names, not numbers).
quantifiable is this module's line for "small enough to draw as a
quantity": a whole number from 1 to QUANTITY_LIMIT. Past that a drawing
stops being support.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

QUANTITY_LIMIT = 20

_NUMERAL = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w]|[.,]\d)")


@dataclass(frozen=True)
class Numeral:
    value: int | float
    text: str
    start: int
    end: int

    @property
    def quantifiable(self) -> bool:
        return isinstance(self.value, int) and 1 <= self.value <= QUANTITY_LIMIT


class NumeralResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    value: int | float
    #: As written, e.g. "1,500".
    text: str
    #: Character offsets in the text, end exclusive.
    start: int
    end: int
    #: A whole number from 1 to 20: small enough to draw as a quantity.
    quantifiable: bool


def numerals_in(text: str | None) -> list[Numeral]:
    found = []
    for match in _NUMERAL.finditer(text or ""):
        whole, fraction = match.group(1).replace(",", ""), match.group(2)
        value: int | float = float(f"{whole}.{fraction}") if fraction else int(whole)
        found.append(Numeral(value, match.group(0), match.start(), match.end()))
    return found


def numeral_payloads(text: str | None) -> list[NumeralResponse]:
    return [
        NumeralResponse(
            value=item.value,
            text=item.text,
            start=item.start,
            end=item.end,
            quantifiable=item.quantifiable,
        )
        for item in numerals_in(text)
    ]

"""SVG charts drawn on the server, so the page carries no script.

Hover reads come from each bar's <title>, which every browser shows as a
tooltip. Every chart sits next to a table or legend, so no figure depends on
colour alone.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from html import escape
from typing import Any

WIDTH = 720
HEIGHT = 220
LEFT = 44
RIGHT = 8
TOP = 10
BOTTOM = 26
GAP = 2  # surface gap between stacked segments and between bars


@dataclass(frozen=True)
class Series:
    label: str
    colour: str
    values: Sequence[float]


def nice_ceiling(value: float) -> float:
    if value <= 0:
        return 1
    magnitude = 10 ** (len(str(int(value))) - 1) if value >= 1 else 1
    for step in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if value <= step * magnitude:
            return step * magnitude
    return 10 * magnitude


def bucket(dates: list[date], series: list[Series]) -> tuple[list[str], list[Series], str]:
    """Days, or weeks once a period is too long to read day by day."""
    if len(dates) <= 92:
        return [f"{day:%-d %b}" for day in dates], series, "day"
    starts = list(range(0, len(dates), 7))
    labels = [f"w/c {dates[i]:%-d %b}" for i in starts]
    grouped = [
        Series(s.label, s.colour, [sum(s.values[i : i + 7]) for i in starts]) for s in series
    ]
    return labels, grouped, "week"


def legend(series: Sequence[Series]) -> str:
    if len(series) < 2:
        return ""
    items = "".join(
        f'<span><i style="background:{s.colour}"></i>{escape(s.label)}</span>' for s in series
    )
    return f'<div class="legend">{items}</div>'


def stacked_bars(
    dates: list[date],
    series: list[Series],
    *,
    title: str,
    fmt: Callable[[float], str] = lambda v: f"{v:,.0f}",
) -> str:
    labels, series, unit = bucket(dates, series)
    count = len(labels)
    totals = [sum(s.values[i] for s in series) for i in range(count)]
    top = nice_ceiling(max(totals, default=0))
    plot_w = WIDTH - LEFT - RIGHT
    plot_h = HEIGHT - TOP - BOTTOM
    slot = plot_w / max(count, 1)
    bar_w = max(min(slot - GAP, 28), 1.5)
    parts = [
        f'<svg class="chart" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        f'aria-label="{escape(title)}">'
    ]
    for tick in range(5):
        value = top * tick / 4
        y = TOP + plot_h - plot_h * tick / 4
        parts.append(
            f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y:.1f}" y2="{y:.1f}" '
            f'stroke="rgba(43,43,47,{0.16 if tick == 0 else 0.07})"/>'
            f'<text x="{LEFT - 6}" y="{y + 3.5:.1f}" text-anchor="end">{escape(fmt(value))}</text>'
        )
    every = max(1, round(count / 8))
    for i in range(count):
        x = LEFT + slot * i + (slot - bar_w) / 2
        base: float = TOP + plot_h
        lines = [f"{labels[i]} ({unit})"]
        for s in series:
            value = s.values[i]
            lines.append(f"{s.label}: {fmt(value)}")
            if value <= 0:
                continue
            h = plot_h * value / top
            seg = max(h - (GAP if base < TOP + plot_h else 0), 0.8)
            y = base - h
            parts.append(
                f'<rect class="bar" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                f'height="{seg:.1f}" rx="{min(3, bar_w / 3):.1f}" fill="{s.colour}">'
                f"<title>{escape(chr(10).join(lines))}</title></rect>"
            )
            base = y
        hit = escape(chr(10).join(lines))
        parts.append(
            f'<rect x="{LEFT + slot * i:.1f}" y="{TOP}" width="{slot:.1f}" height="{plot_h}" '
            f'fill="transparent"><title>{hit}</title></rect>'
        )
        if i % every == 0:
            parts.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{HEIGHT - 8}" text-anchor="middle">'
                f"{escape(labels[i])}</text>"
            )
    parts.append("</svg>")
    return (
        legend(series) + '<div class="chart-viewport" tabindex="0" role="region" '
        'aria-label="Daily activity chart; scroll horizontally on small screens">'
        + "".join(parts)
        + "</div>"
    )


def daily_values(
    dates: list[date],
    rows: Sequence[dict[str, Any]],
    value: Callable[[dict[str, Any]], float],
    keep: Callable[[dict[str, Any]], bool] = lambda row: True,
) -> list[float]:
    index = {day.isoformat(): i for i, day in enumerate(dates)}
    values = [0.0] * len(dates)
    for row in rows:
        i = index.get(str(row["date"]))
        if i is not None and keep(row):
            values[i] += value(row)
    return values


def money_in(currency: str) -> Callable[[dict[str, Any]], float]:
    def amount(row: dict[str, Any]) -> float:
        total = Decimal(0)
        for key in ("estimatedCost", "costAtCurrentRates"):
            costs = row.get(key) or {}
            total += Decimal(str(costs.get(currency, 0)))
        return float(total)

    return amount


def span(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]

"""Scannable report summaries and progressive disclosure over existing aggregates."""

import math
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any

from nevo.ops.dashboard.shell import FAILURE, NAVY, VIOLET

ROUTES = {"individual": "Individual", "school": "School", "unknown": "Unattributed"}


def get(item: Any, path: str) -> Any:
    for key in path.split("."):
        item = item.get(key) if isinstance(item, dict) else None
    return item


def number(item: Any) -> float | None:
    if isinstance(item, bool) or not isinstance(item, (int, float, Decimal)):
        return None
    value = float(item)
    return value if math.isfinite(value) and value >= 0 else None


def display(item: Any, *, seconds: bool = False) -> str:
    numeric = number(item)
    if numeric is None:
        return '<span class="metric-unknown" title="Unavailable or withheld">—</span>'
    if seconds:
        if numeric >= 3600:
            text = f"{numeric / 3600:,.1f}h"
        elif numeric >= 60:
            text = f"{numeric / 60:,.1f}m"
        else:
            text = f"{numeric:,.0f}s"
    else:
        text = f"{numeric:,.0f}" if numeric.is_integer() else f"{numeric:,.1f}"
    return escape(text)


def metric(
    label: str, values: Sequence[tuple[str, Any]], detail: str = "", *, seconds: bool = False
) -> str:
    values = list(values) or [("No reportable evidence", None)]
    if len(values) == 1:
        scope, value = values[0]
        content = f'<div class="metric-number">{display(value, seconds=seconds)}</div>'
        content += f'<span class="metric-scope">{escape(scope)}</span>'
    else:
        content = (
            '<dl class="metric-breakdown">'
            + "".join(
                f"<div><dt>{escape(scope)}</dt><dd>{display(value, seconds=seconds)}</dd></div>"
                for scope, value in values
            )
            + "</dl>"
        )
    return (
        '<article class="metric-card"><h2>'
        + escape(label)
        + "</h2>"
        + content
        + (f'<p class="metric-caption">{escape(detail)}</p>' if detail else "")
        + "</article>"
    )


def metrics(cards: Sequence[str]) -> str:
    return '<div class="metric-grid">' + "".join(cards) + "</div>"


def amounts(label: str, groups: Sequence[tuple[str, Any]], *, currency: str | None = None) -> str:
    rows = []
    for scope, raw in groups:
        values = {currency: raw} if currency else raw
        if not isinstance(values, dict) or not values:
            rows.append(f"<div><dt>{escape(scope)}</dt><dd>—</dd></div>")
            continue
        for unit, amount in values.items():
            try:
                parsed = Decimal(str(amount))
                text = format(parsed.normalize(), ",f") if parsed.is_finite() else "—"
            except (InvalidOperation, ValueError, TypeError):
                text = "—"
            rows.append(
                f"<div><dt>{escape(scope)} · {escape(str(unit))}</dt><dd>{escape(text)}</dd></div>"
            )
    return (
        f'<article class="metric-card"><h2>{escape(label)}</h2>'
        '<dl class="metric-breakdown money-breakdown">' + "".join(rows) + "</dl></article>"
    )


def route_values(report: dict[str, Any], path: str) -> list[tuple[str, Any]]:
    routes = report.get("routes") or []
    if isinstance(routes, dict):
        return [
            (ROUTES.get(route, "Unattributed"), get(row, path)) for route, row in routes.items()
        ]
    return [(ROUTES.get(row.get("route"), "Unattributed"), get(row, path)) for row in routes]


def bars(title: str, rows: Sequence[tuple[str, Any]], *, unit: str = "", note: str = "") -> str:
    usable = [(label, value) for label, raw in rows if (value := number(raw)) is not None]
    missing = len(rows) - len(usable)
    if not usable:
        return (
            '<section class="chart-card"><h2>' + escape(title) + '</h2><div class="chart-empty">'
            '<span class="empty-mark" aria-hidden="true">∿</span>'
            "<p>No reportable evidence yet</p><small>Unavailable and withheld"
            " values stay unknown.</small>"
            "</div>"
            + (f'<p class="chart-caption">{escape(note)}</p>' if note else "")
            + "</section>"
        )
    maximum = max((value for _, value in usable), default=0) or 1
    body = []
    for i, (label, value) in enumerate(usable):
        colour = (NAVY, VIOLET, FAILURE)[i % 3]
        body.append(
            '<div class="bar-row"><span class="bar-label">'
            + escape(label)
            + '</span><span class="bar-track"><i style="width:'
            + f"{value / maximum * 100:.3f}%;background:{colour}"
            + '"></i></span><strong>'
            + display(value)
            + (f" {escape(unit)}" if unit else "")
            + "</strong></div>"
        )
    caption = note + (f" {missing} unavailable/withheld groups omitted." if missing else "")
    return (
        '<section class="chart-card"><h2>'
        + escape(title)
        + '</h2><div class="bar-chart">'
        + "".join(body)
        + "</div>"
        + (f'<p class="chart-caption">{escape(caption)}</p>' if caption else "")
        + "</section>"
    )


def _day_label(raw: str, *, year: bool = False) -> str:
    try:
        return date.fromisoformat(raw).strftime("%-d %b %Y" if year else "%-d %b")
    except ValueError:
        return raw


def trend(
    title: str, labels: Sequence[str], series: Sequence[tuple[str, Sequence[Any]]], note: str
) -> str:
    values = [n for _, points in series for raw in points if (n := number(raw)) is not None]
    if not labels or not values:
        return bars(title, [], note=note)
    if len(labels) == 1:
        return bars(
            f"{title} on {_day_label(labels[0], year=True)}",
            [(name, points[0] if points else None) for name, points in series],
            note=note,
        )
    width, height, left, top, bottom = 760, 228, 42, 18, 36
    ceiling = max(values) or 1
    plot_h, plot_w = height - top - bottom, width - left - 18
    parts = [
        f'<svg class="trend-chart" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{escape(title)}">'
    ]
    for tick in range(5):
        y = top + plot_h - plot_h * tick / 4
        parts.append(
            f'<line x1="{left}" x2="{width - 18}" y1="{y:.1f}" y2="{y:.1f}" '
            'class="chart-gridline"/>'
            f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">'
            f"{ceiling * tick / 4:,.0f}</text>"
        )
    legend = []
    for index, (name, points) in enumerate(series):
        colour = (NAVY, VIOLET, FAILURE)[index % 3]
        legend.append(f'<span><i style="background:{colour}"></i>{escape(name)}</span>')
        path: list[str] = []
        for i, raw in enumerate(points[: len(labels)]):
            value = number(raw)
            if value is None:
                if path:
                    parts.append(
                        f'<polyline points="{" ".join(path)}" fill="none" '
                        f'stroke="{colour}" stroke-width="2.5"/>'
                    )
                    path = []
                continue
            x = left + plot_w * i / max(len(labels) - 1, 1)
            y = top + plot_h * (1 - value / ceiling)
            path.append(f"{x:.1f},{y:.1f}")
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{colour}">'
                f"<title>{escape(labels[i])} · {escape(name)}: {value:,.1f}</title></circle>"
            )
        if path:
            parts.append(
                f'<polyline points="{" ".join(path)}" fill="none" '
                f'stroke="{colour}" stroke-width="2.5"/>'
            )
    intervals = min(5, len(labels) - 1)
    ticks = {round(i * (len(labels) - 1) / intervals) for i in range(intervals + 1)}
    for i, label in enumerate(labels):
        if i in ticks:
            x = left + plot_w * i / max(len(labels) - 1, 1)
            parts.append(
                f'<text x="{x:.1f}" y="{height - 8}" text-anchor="middle">'
                f"{escape(_day_label(label))}</text>"
            )
    parts.append("</svg>")
    return (
        '<section class="chart-card"><h2>'
        + escape(title)
        + '</h2><div class="chart-legend">'
        + "".join(legend)
        + "</div>"
        + '<div class="chart-viewport" tabindex="0" role="region" '
        'aria-label="Time series chart; scroll horizontally on small screens">'
        + "".join(parts)
        + "</div>"
        + f'<p class="chart-caption">{escape(note)}</p></section>'
    )


def disclosure(title: str, body: str) -> str:
    return (
        f'<details class="detail-card"><summary>{escape(title)}</summary>'
        f"<div>{body}</div></details>"
    )


def workspace(views: Sequence[tuple[str, str, str, str]]) -> str:
    links = "".join(
        f'<a id="tab-{key}" href="#{key}" data-view-link="{key}">{escape(label)}</a>'
        for key, label, _, _ in views
    )
    panels = []
    for i, (key, label, description, body) in enumerate(views):
        intro = f'<p class="view-intro">{escape(description)}</p>' if description else ""
        panels.append(
            f'<details id="{key}" class="view-section" '
            f'data-view="{key}"{" open" if i == 0 else ""}>'
            f'<summary>{escape(label)}</summary><div class="view-content">'
            f"{intro}{body}</div></details>"
        )
    return (
        '<div class="report-workspace" data-workspace><nav class="view-nav" '
        'data-view-nav aria-label="Report sections">'
        + links
        + "</nav>"
        + "".join(panels)
        + "</div>"
    )


def observation_note(text: str) -> str:
    return f'<p class="observation-note">{escape(text)}</p>'


def product_routes(
    data: dict[str, Any], supported: Sequence[str] = ("individual", "school", "unknown")
) -> list[str]:
    """Display scopes only; never compute a combined product population."""
    filters = data.get("filters") or {}
    selected = filters.get("route", "all")
    if selected != "all":
        return [selected] if selected in supported else []
    routes = list(supported)
    if (filters.get("schoolId") or filters.get("classId")) and "school" in routes:
        routes.remove("school")
        routes.insert(0, "school")
    return routes


def product_value(report: dict[str, Any], path: str, route: str) -> Any:
    routes = report.get("routes") or []
    if isinstance(routes, dict):
        return get(routes.get(route), path)
    return get(next((row for row in routes if row.get("route") == route), None), path)


def product_metric(
    report: dict[str, Any],
    route: str,
    path: str,
    label: str,
    detail: str = "",
    *,
    seconds: bool = False,
) -> str:
    return metric(
        label,
        [(ROUTES.get(route, route), product_value(report, path, route))],
        detail,
        seconds=seconds,
    )


def product_focus(
    views: Sequence[tuple[str, str]], *, key: str, label: str = "Product view"
) -> str:
    """Independent product tabs can live inside a report section without changing its URL."""
    links, panels = [], []
    for index, (route, content) in enumerate(views):
        identifier = escape(f"{key}-{route}")
        item_label = escape(ROUTES.get(route, route))
        links.append(f'<a href="#{identifier}" data-product-link="{identifier}">{item_label}</a>')
        panels.append(
            f'<details id="{identifier}" data-product-panel="{identifier}" '
            f'data-product-route="{escape(route)}"'
            + (" open" if index == 0 else "")
            + f"><summary>{item_label}</summary><div>{content}</div></details>"
        )
    return (
        '<div class="product-focus" data-product-focus>'
        f'<nav class="product-nav" aria-label="{escape(label)}">'
        + "".join(links)
        + "</nav>"
        + "".join(panels)
        + "</div>"
    )


def dialog(title: str, body: str, *, drawer: bool = True) -> str:
    mode = "drawer" if drawer else "modal"
    return (
        f'<details class="supporting-dialog" data-ui-dialog="{mode}">'
        f"<summary>{escape(title)}</summary><div>{body}</div></details>"
    )

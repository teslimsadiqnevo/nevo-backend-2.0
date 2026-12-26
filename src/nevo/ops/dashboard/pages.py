"""The dashboard's pages, each built from the media usage report."""

from collections.abc import Callable, Iterable
from datetime import timedelta
from decimal import Decimal
from html import escape
from typing import Any

from nevo.ops.dashboard import presentation as ui
from nevo.ops.dashboard.charts import Series, daily_values, money_in, stacked_bars
from nevo.ops.dashboard.shell import (
    BASE,
    FAILURE,
    NAVY,
    VIOLET,
    Period,
    page,
)

Row = dict[str, Any]
DASH = "\u2013"
NONE = f'<span class="muted">{DASH}</span>'

OPERATIONS = {
    None: "Generation runs",
    "safety_image_prompt": "Safety check: image prompt",
    "safety_illustration_source": "Safety check: source illustration",
    "safety_image_output": "Safety check: finished image",
    "safety_image_cached": "Safety check: cached image",
    "image_generation": "Image generation",
    "image_review": "Educational review",
    "synthesis": "Voice synthesis",
    "voice_catalogue": "Voice list",
    "job_read": "Job status checks",
}

REASONS = {
    "http_400": "Bad request (400)",
    "http_401": "Key refused (401)",
    "http_402": "Out of credit (402)",
    "http_422": "Request rejected (422)",
    "http_429": "Rate limited (429)",
    "CancelledError": "Cancelled",
    "WriteTimeout": "Timed out",
    "ReadTimeout": "Timed out",
    "AudioGenerationError": "Audio not made",
    "_OutOfCredit": "Expected credit limit",
    "VisualGenerationError": "Image not made",
    "VisualEducationalReviewError": "Failed educational review",
    "ProgrammingError": "Error in our code",
}

PROVIDERS = {"openai": "OpenAI", "anthropic": "Anthropic", "yarngpt": "YarnGPT", None: "Nevo"}
SYMBOLS = {"USD": "$", "NGN": "₦", "GBP": "£", "EUR": "€"}


def money(currency: str, amount: Decimal | float) -> str:
    value = Decimal(str(amount))
    places = 2 if currency != "NGN" or value < 100 else 0
    symbol = SYMBOLS.get(currency)
    text = f"{value:,.{places}f}"
    return f"{symbol}{text}" if symbol else f"{escape(currency)} {text}"


def reason_label(code: str) -> str:
    if code in REASONS:
        return REASONS[code]
    if code.startswith("http_5"):
        return f"Provider error ({code[5:]})"
    if code.startswith("http_"):
        return f"Refused ({code[5:]})"
    return code


def operation_label(group: Row) -> str:
    return OPERATIONS.get(group["operation"], str(group["operation"]).replace("_", " "))


def attempts(group: Row) -> int:
    return int(group["calls"] or group["runs"])


def rate(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else DASH


def total_costs(groups: Iterable[Row], *, repriced: bool = True) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for group in groups:
        keys = ("estimatedCost", "costAtCurrentRates") if repriced else ("estimatedCost",)
        for key in keys:
            for currency, amount in (group.get(key) or {}).items():
                totals[currency] = totals.get(currency, Decimal(0)) + Decimal(str(amount))
    return totals


def tile(label: str, value: str, detail: str = "", *, warn: bool = False) -> str:
    cls = "tile warn" if warn else "tile"
    detail_html = f'<div class="d">{detail}</div>' if detail else ""
    return (
        f'<div class="{cls}"><div class="k">{label}</div>'
        f'<div class="v">{value}</div>{detail_html}</div>'
    )


def card(title: str, sub: str, body: str) -> str:
    sub_html = f'<p class="sub">{sub}</p>' if sub else ""
    return f'<section class="card"><h2>{title}</h2>{sub_html}{body}</section>'


def table(head: list[tuple[str, bool]], rows: list[list[str]], empty: str) -> str:
    cols = "".join(f'<th scope="col"{" class=n" if n else ""}>{h}</th>' for h, n in head)
    if not rows:
        rows_html = f'<tr><td colspan="{len(head)}" class="muted">{empty}</td></tr>'
    else:
        rows_html = "".join(
            "<tr>"
            + "".join(
                f"<td{' class=n' if head[i][1] else ''}>{cell}</td>" for i, cell in enumerate(row)
            )
            + "</tr>"
            for row in rows
        )
    return (
        '<div class="data-table" data-table><div class="scroll" tabindex="0" '
        'role="region" aria-label="Scrollable data table">'
        f"<table><thead><tr>{cols}</tr></thead>"
        f"<tbody>{rows_html}</tbody></table></div></div>"
    )


def meter(part: int, whole: int) -> str:
    width = 0 if not whole else round(100 * part / whole)
    return f'<span class="meter"><b style="width:{width}%"></b></span>{rate(part, whole)}'


def top_reasons(group: Row, limit: int = 2) -> str:
    reasons = sorted((group.get("failureReasons") or {}).items(), key=lambda kv: -kv[1])
    if not reasons:
        return NONE
    listed = ", ".join(f"{escape(reason_label(code))} \u00d7 {n:,}" for code, n in reasons[:limit])
    return f'<span class="w">{listed}</span>'


def group_costs(group: Row) -> str:
    recorded = group.get("estimatedCost") or {}
    later = group.get("costAtCurrentRates") or {}
    parts = [money(c, a) for c, a in recorded.items()]
    parts += [f"{money(c, a)}*" for c, a in later.items()]
    unresolved = group.get("unpricedUnresolved", 0)
    if unresolved and parts:
        parts.append(f'<span class="muted">+ {unresolved:,} unknown</span>')
    if parts:
        return ", ".join(parts)
    if group.get("unpricedAccepted"):
        return '<span class="muted">unknown</span>'
    return NONE


def failure_table(groups: list[Row]) -> str:
    ranked = sorted(
        (g for g in groups if attempts(g)),
        key=lambda g: (-(g["failed"] / attempts(g)), -g["failed"]),
    )
    rows = [
        [
            escape(operation_label(g)),
            escape(f"{g['medium'].title()} · {PROVIDERS.get(g['provider'], g['provider'])}"),
            f"{attempts(g):,}",
            f"{g['failed']:,}",
            meter(g["failed"], attempts(g)),
            top_reasons(g),
        ]
        for g in ranked
    ]
    return table(
        [
            ("Step", False),
            ("Where", False),
            ("Attempts", True),
            ("Failed", True),
            ("Failure rate", False),
            ("Main reasons", False),
        ],
        rows,
        "Nothing recorded in this period.",
    )


def step_table(groups: list[Row], *, audio: bool) -> str:
    rows = []
    for g in sorted(groups, key=lambda g: (g["operation"] is not None, -attempts(g))):
        usage = g.get("usageTotals") or {}
        if audio:
            amount = (
                f"{g['uniqueAcceptedCharacters']:,} characters"
                if g["operation"] == "synthesis"
                else ""
            )
        else:
            tokens_in = usage.get("input_tokens", 0)
            tokens_out = usage.get("output_tokens", 0)
            amount = f"{tokens_in:,} in · {tokens_out:,} out" if tokens_in or tokens_out else ""
        rows.append(
            [
                escape(operation_label(g)),
                escape(PROVIDERS.get(g["provider"], g["provider"]) or ""),
                escape(g["model"] or DASH),
                f"{attempts(g):,}",
                f"{g['retries']:,}" if g["calls"] else DASH,
                meter(g["failed"], attempts(g)),
                top_reasons(g, 3),
                amount or NONE,
                group_costs(g),
            ]
        )
    return table(
        [
            ("Step", False),
            ("Provider", False),
            ("Model", False),
            ("Attempts", True),
            ("Retries", True),
            ("Failure rate", False),
            ("Reasons", False),
            ("Usage", False),
            ("Estimated cost", False),
        ],
        rows,
        "Nothing recorded in this period.",
    )


def spend_note(groups: list[Row]) -> str:
    notes = []
    later = total_costs(groups, repriced=True)
    recorded = total_costs(groups, repriced=False)
    repriced = {c: later[c] - recorded.get(c, Decimal(0)) for c in later}
    repriced = {c: a for c, a in repriced.items() if a}
    if repriced:
        amounts = ", ".join(money(c, a) for c, a in repriced.items())
        notes.append(
            f"* Includes {amounts} for calls recorded before a price was set, "
            "priced at today's rate."
        )
    unknown = sum(
        int(
            g.get(
                "unpricedUnresolved",
                g.get("unpricedAccepted", 0) if not g.get("costAtCurrentRates") else 0,
            )
            or 0
        )
        for g in groups
    )
    if unknown:
        notes.append(
            f"{unknown:,} accepted calls have no price, so their cost is unknown, not zero."
        )
    if not notes:
        return ""
    cls = "note warn" if unknown else "note"
    return f'<p class="{cls}">{" ".join(notes)}</p>'


def by_medium(groups: list[Row], medium: str) -> list[Row]:
    return [g for g in groups if g["medium"] == medium]


def runs_chart(period: Period, daily: list[Row], medium: str, title: str) -> str:
    dates = period.dates()

    def runs(row: Row) -> bool:
        return row["medium"] == medium and row["provider"] is None

    made = daily_values(dates, daily, lambda r: r["assetWrites"], runs)
    cached = daily_values(dates, daily, lambda r: r["cacheHits"], runs)
    failed = daily_values(dates, daily, lambda r: r["failed"], runs)
    return stacked_bars(
        dates,
        [
            Series("Made", NAVY, made),
            Series("Reused from cache", VIOLET, cached),
            Series("Failed", FAILURE, failed),
        ],
        title=title,
    )


def spend_chart(period: Period, daily: list[Row], currency: str, medium: str | None = None) -> str:
    dates = period.dates()
    values = daily_values(
        dates,
        daily,
        money_in(currency),
        (lambda r: r["medium"] == medium) if medium else (lambda r: True),
    )
    return stacked_bars(
        dates,
        [Series(f"Estimated {currency}", NAVY, values)],
        title=f"Estimated spend per day in {currency}",
        fmt=lambda v: money(currency, v),
    )


def currencies_in(groups: list[Row]) -> list[str]:
    return sorted(total_costs(groups))


# ---------------------------------------------------------------- pages


def overview(data: Row, period: Period, sort: str, direction: str) -> str:
    groups: list[Row] = data["groups"]
    daily: list[Row] = data["daily"]
    calls = sum(g["calls"] for g in groups)
    call_failures = sum(g["failed"] for g in groups if g["calls"])
    runs = sum(g["runs"] for g in groups)
    cache = sum(g["cacheHits"] for g in groups)
    written = data["distinctAssetsWrittenInWindow"]
    costs = total_costs(groups)
    tiles = []
    for currency in sorted(costs):
        where = sorted(
            {
                str(PROVIDERS.get(g["provider"], g["provider"]))
                for g in groups
                if currency in (g.get("estimatedCost") or {})
                or currency in (g.get("costAtCurrentRates") or {})
            }
        )
        tiles.append(
            tile(
                f"Estimated spend, {currency}",
                money(currency, costs[currency]),
                escape(", ".join(where)),
            )
        )
    if not costs:
        tiles.append(tile("Estimated spend", DASH, "No priced calls in this period"))
    tiles.append(
        tile(
            "Provider calls",
            f"{calls:,}",
            f"{call_failures:,} failed ({rate(call_failures, calls)})",
            warn=bool(calls) and call_failures / calls > 0.25,
        )
    )
    tiles.append(
        tile(
            "Assets written",
            f"{sum(written.values()):,}",
            f"{written.get('image', 0):,} images · {written.get('audio', 0):,} audio",
        )
    )
    tiles.append(
        tile("Reused from cache", rate(cache, runs), f"{cache:,} of {runs:,} generation runs")
    )
    previous_groups = (data.get("previous") or {}).get("groups", [])
    if data.get("previous"):
        prior_calls = sum(g["calls"] for g in previous_groups)
        prior_text = (
            f"{(calls - prior_calls) / prior_calls:+.0%}"
            if prior_calls
            else "New activity"
            if calls
            else "No change"
        )
        tiles.append(
            tile(
                "Calls vs previous period",
                prior_text,
                f"{prior_calls:,} calls in the previous {period.days} days",
            )
        )
    dates = period.dates()

    def provider_call(row: Row) -> bool:
        return row["provider"] is not None

    calls_ok = daily_values(dates, daily, lambda r: r["calls"] - r["failed"], provider_call)
    calls_bad = daily_values(dates, daily, lambda r: r["failed"], provider_call)
    charts = card(
        "Provider calls per day",
        "Every request Nevo sent to OpenAI, Anthropic and YarnGPT.",
        stacked_bars(
            dates,
            [Series("Accepted", NAVY, calls_ok), Series("Failed", FAILURE, calls_bad)],
            title="Provider calls per day",
        ),
    )
    cost_count = len(costs) or 1
    cost_views = [
        (
            currency,
            card(
                f"Spend per day, {currency}",
                "Estimates from recorded usage; not a provider invoice.",
                spend_chart(period, daily, currency),
            ),
        )
        for currency in currencies_in(groups)
    ]
    cost_content = '<div class="tiles">' + "".join(tiles[:cost_count]) + "</div>"
    cost_content += spend_note(groups)
    cost_content += (
        ui.product_focus(cost_views, key="media-currency", label="Currency view")
        if cost_views
        else ""
    )
    body = ui.workspace(
        [
            (
                "overview",
                "Overview",
                "Provider activity and asset reuse.",
                '<div class="tiles">'
                + "".join(tiles[cost_count : cost_count + 3])
                + "</div>"
                + charts,
            ),
            ("costs", "Costs", "Currency estimates stay separate.", cost_content),
            (
                "failures",
                "Failures",
                "Inspect the steps that need attention.",
                card(
                    "Failures by step",
                    "YarnGPT 402 limits are expected; other failures need inspection.",
                    failure_table(groups),
                ),
            ),
            (
                "records",
                "Records",
                "Search and inspect the loaded groups.",
                card(
                    "Every record",
                    "Click a column to sort.",
                    all_records(groups, period, sort, direction),
                ),
            ),
            (
                "comparison",
                "Previous period",
                "Compare equal-length reporting windows.",
                comparison(data, period),
            ),
        ]
    )
    return page(
        active="Overview",
        title="Media usage",
        lede="What lesson images and narration cost, and where they fail.",
        body=body,
        period=period,
        tracking_since=since(data),
        toolbar_actions=export_links(period),
    )


SORTS: dict[str, Callable[[Row], Any]] = {
    "medium": lambda g: g["medium"],
    "provider": lambda g: g["provider"] or "",
    "operation": operation_label,
    "runs": lambda g: g["runs"],
    "calls": lambda g: g["calls"],
    "failed": lambda g: g["failed"],
    "retries": lambda g: g["retries"],
    "characters": lambda g: g["uniqueAcceptedCharacters"],
    "unpriced": lambda g: g["unknownCostCalls"],
    "cost": lambda g: sum(Decimal(str(v)) for v in total_costs([g]).values()),
}


def all_records(groups: list[Row], period: Period, sort: str, direction: str) -> str:
    key = SORTS.get(sort, SORTS["calls"])
    ordered = sorted(groups, key=key, reverse=direction != "asc")
    columns = [
        ("Media", "medium", False),
        ("Provider", "provider", False),
        ("Model", None, False),
        ("Operation", "operation", False),
        ("Runs", "runs", True),
        ("Cache hits", None, True),
        ("Writes", None, True),
        ("Calls", "calls", True),
        ("Retries", "retries", True),
        ("Failures", "failed", True),
        ("Unfinished", None, True),
        ("Unique accepted characters", "characters", True),
        ("Estimated cost", "cost", False),
        ("Unpriced calls", "unpriced", True),
    ]
    head = []
    for label, column, numeric in columns:
        if column:
            flip = "asc" if (sort == column and direction != "asc") else "desc"
            arrow = (" ↓" if direction != "asc" else " ↑") if sort == column else ""
            href = escape(BASE + period.query(sort=column, dir=flip) + "#records")
            head.append((f'<a href="{href}">{label}{arrow}</a>', numeric))
        else:
            head.append((label, numeric))
    rows = [
        [
            escape(g["medium"]),
            escape(PROVIDERS.get(g["provider"], g["provider"]) or ""),
            escape(g["model"] or DASH),
            escape(operation_label(g)),
            f"{g['runs']:,}",
            f"{g['cacheHits']:,}",
            f"{g['assetWrites']:,}",
            f"{g['calls']:,}",
            f"{g['retries']:,}",
            f"{g['failed']:,}",
            f"{g['unfinished']:,}",
            f"{g['uniqueAcceptedCharacters']:,}",
            group_costs(g),
            f"{g['unknownCostCalls']:,}",
        ]
        for g in ordered
    ]
    return table(head, rows, "No usage recorded in this period.")


def since(data: Row) -> str | None:
    started = data.get("trackingStartedAt")
    return f"{started:%-d %b %Y}" if started else None


def images(data: Row, period: Period) -> str:
    groups = by_medium(data["groups"], "image")
    runs = sum(g["runs"] for g in groups)
    failed_runs = sum(g["failed"] for g in groups if g["operation"] is None)
    written = data["distinctAssetsWrittenInWindow"].get("image", 0)
    costs = total_costs(groups)
    usd = costs.get("USD", Decimal(0))
    tiles = [
        tile(
            "Image runs",
            f"{runs:,}",
            f"{failed_runs:,} failed ({rate(failed_runs, runs)})",
            warn=bool(runs) and failed_runs / runs > 0.25,
        ),
        tile("Images written", f"{written:,}", "Distinct files saved in this period"),
        tile("Estimated spend", money("USD", usd), "Generation, review and safety checks"),
        tile(
            "Cost per image written",
            money("USD", usd / written) if written else DASH,
            "All spend divided by images written",
        ),
    ]
    body = ui.workspace(
        [
            (
                "overview",
                "Overview",
                "Image activity in the selected period.",
                '<div class="tiles">'
                + "".join(tiles[:3])
                + "</div>"
                + spend_note(groups)
                + card(
                    "Image runs per day",
                    "One run is one lesson image, from prompt to saved file.",
                    runs_chart(period, data["daily"], "image", "Image runs per day"),
                ),
            ),
            (
                "costs",
                "Costs",
                "Estimates remain separate from provider invoices.",
                '<div class="tiles">'
                + tiles[3]
                + "</div>"
                + card(
                    "Spend per day, USD",
                    "OpenAI image generation plus Anthropic review and safety checks.",
                    spend_chart(period, data["daily"], "USD", "image"),
                ),
            ),
            (
                "steps",
                "Provider steps",
                "Recorded calls, failures and limits.",
                card(
                    "Each step",
                    "Every provider call an image needs, in order of volume. Rate limits "
                    "(429) mean OpenAI refused to take more requests at that moment.",
                    step_table(groups, audio=False),
                ),
            ),
        ]
    )
    return page(
        active="Images",
        title="Images",
        lede="Lesson illustrations: what they cost and where they fail.",
        body=body,
        period=period,
        tracking_since=since(data),
    )


def audio(data: Row, period: Period) -> str:
    groups = by_medium(data["groups"], "audio")
    runs = sum(g["runs"] for g in groups)
    failed_runs = sum(g["failed"] for g in groups if g["operation"] is None)
    synthesis = [g for g in groups if g["operation"] == "synthesis"]
    characters = sum(g["uniqueAcceptedCharacters"] for g in synthesis)
    out_of_credit = sum((g.get("failureReasons") or {}).get("http_402", 0) for g in groups)
    costs = total_costs(groups)
    ngn = costs.get("NGN", Decimal(0))
    dates = period.dates()
    chars = daily_values(
        dates, data["daily"], lambda r: r["characters"], lambda r: r["medium"] == "audio"
    )
    tiles = [
        tile("Narration runs", f"{runs:,}", f"{failed_runs:,} failed ({rate(failed_runs, runs)})"),
        tile("Characters voiced", f"{characters:,}", "Accepted by YarnGPT, each counted once"),
        tile("Estimated spend", money("NGN", ngn), "At ₦250 per 1,000 characters (Growth plan)"),
        tile(
            "Exact credits charged",
            f"{sum(g.get('chargedCredits', 0) for g in groups):,}"
            if any(g.get("jobsWithExactCredits") for g in groups)
            else DASH,
            f"{sum(g.get('jobsWithExactCredits', 0) for g in groups):,} terminal jobs observed; "
            "older jobs may have no credit observation",
        ),
        tile("Out of credit", f"{out_of_credit:,}", "Calls YarnGPT refused with 402"),
    ]
    body = ui.workspace(
        [
            (
                "overview",
                "Overview",
                "Narration activity in the selected period.",
                '<div class="tiles">'
                + "".join(tiles[:3])
                + "</div>"
                + spend_note(groups)
                + card(
                    "Narration runs per day",
                    "One run is one narrated passage.",
                    runs_chart(period, data["daily"], "audio", "Narration runs per day"),
                ),
            ),
            (
                "credits",
                "Credits & usage",
                "Observed charges and credit limits.",
                '<div class="tiles">'
                + "".join(tiles[3:])
                + "</div>"
                + '<p class="note">YarnGPT charges one credit per character '
                "(measured 17 Dec 2026). "
                "Nevo is on the free tier, 5,000 credits a month per key, so credit-"
                "limit refusals are expected. "
                "Estimates use the Growth plan, ₦15,000 for 60,000 credits; plans and "
                "top-ups range from "
                "₦200 to ₦500 per 1,000 characters.</p>"
                + card(
                    "Characters voiced per day",
                    "What YarnGPT accepted to read aloud.",
                    stacked_bars(
                        dates,
                        [Series("Characters", NAVY, chars)],
                        title="Characters voiced per day",
                    ),
                ),
            ),
            (
                "steps",
                "Provider steps",
                "Recorded YarnGPT calls and responses.",
                card(
                    "Each step",
                    "Every YarnGPT call a narration needs, in order of volume.",
                    step_table(groups, audio=True),
                ),
            ),
        ]
    )
    return page(
        active="Audio",
        title="Audio",
        lede="Lesson narration from YarnGPT: volume, credit and failures.",
        body=body,
        period=period,
        tracking_since=since(data),
    )


def assets(data: Row, period: Period) -> str:
    inventory = data["currentAssetInventory"]
    written = data["distinctAssetsWrittenInWindow"]
    tiles = [
        tile(
            f"{medium.title()} in lessons now",
            f"{item['distinctReferencedAssets']:,}",
            f"{item['references']:,} references",
        )
        for medium, item in sorted(inventory.items())
    ]
    rows = [
        [
            escape(medium.title()),
            f"{item['references']:,}",
            f"{item['distinctReferencedAssets']:,}",
            f"{written.get(medium, 0):,}",
        ]
        for medium, item in sorted(inventory.items())
    ]
    body = (
        f'<div class="tiles">{"".join(tiles)}</div>'
        + card(
            "Referenced assets",
            "What lessons point at today, against what was written in this period. "
            "One file can serve several lessons, so references can exceed files.",
            table(
                [
                    ("Media", False),
                    ("References now", True),
                    ("Distinct assets now", True),
                    ("Written in period", True),
                ],
                rows,
                "No assets referenced.",
            ),
        )
        + f'<p class="note">{escape(data["inventoryBasis"])}. '
        "This is not a complete bucket inventory.</p>"
    )
    return page(
        active="Assets",
        title="Assets",
        lede="Images and audio files that lessons use.",
        body=body,
        period=period,
        tracking_since=since(data),
    )


def narration_rate(
    period: Period, form: dict[str, str], result: Row | None, error: str | None
) -> str:
    def field(name: str, label: str, kind: str = "text", extra: str = "") -> str:
        value = escape(form.get(name, ""))
        return f'<label>{label}<input type="{kind}" name="{name}" value="{value}" {extra}></label>'

    checks = [
        ("fullyConsumed", "The credit bought in this cycle was used up"),
        ("zeroOpeningBalance", "The cycle started with no credit left over"),
        ("exclusiveNarrationUse", "The credit was used only for lesson narration"),
        ("trackingCoveredWholeCycle", "Tracking ran for the whole cycle"),
    ]
    boxes = "".join(
        f'<label><input type="checkbox" name="{name}" value="true" required'
        f"{' checked' if form.get(name) == 'true' else ''}>{label}</label>"
        for name, label in checks
    )
    form_html = (
        f'<form class="stack" method="get" action="{BASE}/narration-rate">'
        + field("cycleFrom", "Cycle start (UTC)", "date", "required")
        + field("cycleUntil", "Cycle end (UTC)", "date", "required")
        + field("paidAmount", "Amount paid", "number", 'step="0.01" min="0.01" required')
        + field("refunds", "Refunds", "number", 'step="0.01" min="0"')
        + field("currency", "Currency", "text", 'pattern="[A-Z]{3}" maxlength="3" required')
        + f"<fieldset>{boxes}</fieldset>"
        + '<div><button type="submit" name="run" value="1">Work out the rate</button></div></form>'
    )
    output = ""
    if error:
        output = f'<p class="note warn">{escape(error)}</p>'
    elif result:
        output = card(
            "Effective rate",
            "From what was paid and the characters Nevo recorded. Not YarnGPT's list price, "
            "and it does not change the estimates elsewhere on this dashboard.",
            f'<div class="result">{money(result["currency"], result["effectivePer1000Characters"])}'
            ' <small class="muted">per 1,000 characters</small></div>'
            f'<p class="sub">{money(result["currency"], result["netPaidAmount"])} '
            "paid after refunds, "
            f"{result['observedCharacters']:,} characters recorded.</p>",
        )
    body = output + card(
        "Work out what narration really cost",
        "For a closed billing cycle: enter what was paid and confirm the cycle is clean. "
        "Nevo divides it by the characters it recorded YarnGPT accepting.",
        form_html,
    )
    return page(
        active="Narration rate",
        title="Narration rate",
        lede="The real price per 1,000 characters for a paid YarnGPT cycle.",
        show_period=False,
        body=body,
        period=period,
    )


def words(key: str) -> str:
    out = "".join(f" {c.lower()}" if c.isupper() else c for c in key)
    out = out[:1].upper() + out[1:]
    return {"Ai": "AI"}.get(out, out)


def health(details: dict[str, str], period: Period, evidence: Row | None = None) -> str:
    from nevo.ops.dashboard.health import render

    return render(details, period, evidence or {"state": "unknown"})


def export_links(period: Period) -> str:
    links = "".join(
        f'<a href="{escape(BASE + "/export/" + name + period.query())}">{label} CSV</a>'
        for name, label in (
            ("records", "Records"),
            ("daily", "Daily totals"),
            ("lessons", "Lessons"),
        )
    )
    return ui.dialog("Export CSV", '<div class="export-links">' + links + "</div>", drawer=False)


def comparison(data: Row, period: Period) -> str:
    previous = data.get("previous")
    if previous is None:
        return ""
    current_groups, prior_groups = data["groups"], previous["groups"]
    rows = []

    def change(now: Decimal | int, then: Decimal | int) -> str:
        if not then:
            return "New activity" if now else "No change"
        return f"{(now - then) / then:+.0%}"

    for currency in sorted(set(total_costs(current_groups)) | set(total_costs(prior_groups))):
        now = total_costs(current_groups).get(currency, Decimal(0))
        then = total_costs(prior_groups).get(currency, Decimal(0))
        rows.append(
            [
                f"Estimated spend ({escape(currency)})",
                money(currency, now),
                money(currency, then),
                change(now, then),
            ]
        )
    for label, field in (
        ("Provider calls", "calls"),
        ("Generation runs", "runs"),
        ("Cache hits", "cacheHits"),
    ):
        now = sum(g[field] for g in current_groups)
        then = sum(g[field] for g in prior_groups)
        rows.append([label, f"{now:,}", f"{then:,}", change(now, then)])
    start = period.first - timedelta(days=period.days)
    end = period.first - timedelta(days=1)
    tracking = data.get("trackingStartedAt")
    caveat = ""
    if tracking and tracking.date() > start:
        caveat = (
            " Tracking does not cover the entire comparison; missing history is not zero usage."
        )
    return card(
        "Compared with the previous period",
        f"Previous {period.days} days: {start:%d %b %Y} to {end:%d %b %Y}." + caveat,
        table(
            [("Metric", False), ("This period", True), ("Previous", True), ("Change", True)],
            rows,
            "No comparison available.",
        ),
    )


def lessons(data: Row, period: Period) -> str:
    rows = [
        [
            escape(g["lessonId"] or "Unattributed (older records)"),
            f"{g['runs']:,}",
            f"{g['calls']:,}",
            f"{g['failed']:,}",
            group_costs(g),
            f"{g['unpricedAccepted']:,}",
        ]
        for g in data.get("lessons", [])
    ]
    body = card(
        "Cost per lesson",
        "Media events only. Deleted lessons retain their spend. "
        "Unattributed events stay visible; currencies are kept separate.",
        table(
            [
                ("Lesson ID", False),
                ("Runs", True),
                ("Calls", True),
                ("Failures", True),
                ("Estimated cost", False),
                ("Unpriced accepted", True),
            ],
            rows,
            "No lesson media recorded in this period.",
        ),
    ) + spend_note(data["groups"])
    return page(
        active="Lesson costs",
        title="Lesson costs",
        lede="Trace media spend to a lesson.",
        body=body,
        period=period,
        tracking_since=since(data),
        toolbar_actions=export_links(period),
    )


def reconcile(data: Row, period: Period, currency: str, paid: Decimal | None, provider: str) -> str:
    groups = [g for g in data["groups"] if g["provider"] == provider]
    estimate_total = total_costs(groups).get(currency)
    output = ""
    if paid is not None:
        covered = not any(g.get("unpricedUnresolved", 0) for g in groups)
        if estimate_total is None:
            output = '<p class="note warn">No estimate in this currency for this provider. '
            output += "A variance cannot be calculated.</p>"
        else:
            output = card(
                "Invoice comparison",
                "A manual comparison, not an accounting entry.",
                '<div class="tiles">'
                + tile("Actual amount", money(currency, paid))
                + tile("Estimated amount", money(currency, estimate_total))
                + tile("Actual minus estimate", money(currency, paid - estimate_total))
                + '</div><p class="sub">Differences can include tax, unused top-up credit, '
                "calls outside Nevo, and incomplete tracking. Match provider, currency "
                "and billing dates before interpreting this difference.</p>",
            )
            if not covered:
                output += '<p class="note warn">Some accepted calls are unpriced. '
                output += "The estimate is incomplete.</p>"
    options = "".join(
        f'<option value="{p}"{" selected" if p == provider else ""}>{label}</option>'
        for p, label in PROVIDERS.items()
        if p
    )
    form = (
        f'<form class="stack" method="get" action="{BASE}/reconcile">'
        f'<label>From (UTC)<input type="date" name="from" value="{period.first}" required></label>'
        f'<label>Until (UTC)<input type="date" name="until" value="{period.last}" required></label>'
        f'<label>Provider<select name="provider">{options}</select></label>'
        f'<label>Currency<input name="currency" value="{escape(currency)}" '
        'pattern="[A-Z]{3}" maxlength="3" required></label>'
        f'<label>Invoice / net top-up amount<input type="number" name="paid" min="0" '
        f'step="0.0001" value="{paid if paid is not None else ""}" required></label>'
        '<div><button type="submit">Compare amounts</button></div></form>'
    )
    return page(
        active="Invoice comparison",
        title="Invoice comparison",
        lede="Compare a provider invoice or top-up with recorded media estimates.",
        body=output
        + card(
            "Match a billing period",
            "Amounts entered here are not saved. "
            "For consumed YarnGPT credit, use Narration rate to calculate a unit rate.",
            form,
        )
        + spend_note(groups),
        period=period,
        show_period=False,
    )

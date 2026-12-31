"""The frame every dashboard page shares: brand, sidebar, period bar."""

from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlencode

BASE = "/api/ops/media-usage/view"
FONT_ROUTE = f"{BASE}/assets/inter-latin.woff2"
LOGO_ROUTE = "/email-assets/nevo-logo.png"
SCRIPT_ROUTE = f"{BASE}/assets/dashboard.js"

# The frontend's brand tokens (nevo-frontend-2.0 src/app/globals.css).
NAVY = "#3b3f6e"
CREAM = "#f7f1e6"
CREAM_ELEVATED = "#ede8dc"
CREAM_INSET = "#e5dfd3"
VIOLET = "#9a9ccb"
VIOLET_TEXT = "#5b5e8f"
NEAR_BLACK = "#2b2b2f"
# Not a brand colour: failures need a hue apart from navy for every reader.
# Checked against cream and navy for colour-blind separation (dataviz validator).
FAILURE = "#c2703d"
FAILURE_TEXT = "#9a4f22"

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
    "img-src 'self'; font-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)

PRESETS = (7, 30, 90)


@dataclass(frozen=True)
class Period:
    """Whole UTC days, both ends included."""

    first: date
    last: date

    @property
    def days(self) -> int:
        return (self.last - self.first).days + 1

    def query(self, **extra: str) -> str:
        params = {"from": self.first.isoformat(), "until": self.last.isoformat(), **extra}
        return "?" + urlencode(params)

    def dates(self) -> list[date]:
        return [self.first + timedelta(days=offset) for offset in range(self.days)]

    def label(self) -> str:
        if self.first.year == self.last.year:
            return f"{self.first:%-d %b} to {self.last:%-d %b %Y}"
        return f"{self.first:%-d %b %Y} to {self.last:%-d %b %Y}"


# label, path, icon (24px stroke paths, lucide-style)
PAGES: tuple[tuple[str, str, str], ...] = (
    (
        "Operations overview",
        "/operations-overview",
        '<rect x="3" y="3" width="7" height="7" rx="1.5"/>'
        '<path d="M14 4h7M14 8h7M3 15h18M3 20h18"/>',
    ),
    (
        "Term report",
        "/term-report",
        '<path d="M5 3h14v18H5zM8 7h8M8 11h8M8 15h5"/>',
    ),
    (
        "Learning outcomes",
        "/learning-outcomes",
        '<path d="M4 20V5M4 20h16M8 15l4-5 4 2 4-7"/>',
    ),
    (
        "Overview",
        "",
        '<rect x="3" y="3.5" width="7" height="7" rx="1.6"/><rect x="14" y="3.5" width="7" '
        'height="7" rx="1.6"/><rect x="3" y="13.5" width="7" height="7" rx="1.6"/>'
        '<rect x="14" y="13.5" width="7" height="7" rx="1.6"/>',
    ),
    (
        "Learning and engagement",
        "/learning-experience",
        '<path d="M4 19V5h16v14zM8 15l3-5 3 3 3-6"/>',
    ),
    (
        "Product operations",
        "/product-operations",
        '<path d="M4 4h16v16H4zM7 8h10M7 12h4M7 16h7"/>',
    ),
    (
        "Money and obligations",
        "/money-obligations",
        '<path d="M5 3h14v18l-3-2-4 2-4-2-3 2zM8 7h8M8 11h8M8 15h4"/>',
    ),
    (
        "Images",
        "/images",
        '<rect x="3" y="4" width="18" height="16" rx="2.2"/><circle cx="9" cy="10" r="1.8"/>'
        '<path d="m21 16-4.5-4.5L7 20"/>',
    ),
    (
        "Audio",
        "/audio",
        '<path d="M3 12h2M7 8v8M11 5v14M15 9v6M19 7v10M21 12h0"/>',
    ),
    (
        "Assets",
        "/assets",
        '<path d="m12 3 8.5 4.5L12 12 3.5 7.5z"/><path d="m3.5 12 8.5 4.5 8.5-4.5"/>'
        '<path d="m3.5 16.5 8.5 4.5 8.5-4.5"/>',
    ),
    (
        "Lesson repairs",
        "/lesson-repairs",
        '<path d="M14.5 5.5a4 4 0 0 0 5 5L11 19a2.8 2.8 0 0 1-4-4zM5 5l4 4"/>',
    ),
    ("Lesson costs", "/lessons", '<path d="M4 3h16v18H4zM8 7h8M8 12h8M8 17h4"/>'),
    ("Invoice comparison", "/reconcile", '<path d="M5 3h14v18l-3-2-4 2-4-2-3 2zM8 8h8M8 12h8"/>'),
    (
        "Narration rate",
        "/narration-rate",
        '<rect x="5" y="2.5" width="14" height="19" rx="2.2"/><path d="M8.5 6.5h7"/>'
        '<path d="M8.5 11h.01M12 11h.01M15.5 11h.01M8.5 14.5h.01M12 14.5h.01M15.5 14.5h.01'
        'M8.5 18h.01M12 18h.01M15.5 18h.01"/>',
    ),
    (
        "System health",
        "/health",
        '<path d="M3 12h4l2.5-6 5 12 2.5-6h4"/>',
    ),
)

# A page has one home in navigation even when its report spans two subjects.
# Keep PAGES' labels and paths stable: existing views use their label as the
# active-page key and existing bookmarks use these paths.
NAV_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Workspace",
        (
            "Operations overview",
            "System health",
            "Product operations",
            "Learning outcomes",
            "Money and obligations",
        ),
    ),
    ("Learning", ("Learning and engagement",)),
    ("Lesson media", ("Lesson repairs", "Images", "Audio", "Assets", "Overview")),
    ("Finance tools", ("Lesson costs", "Invoice comparison", "Narration rate")),
    ("Reporting", ("Term report",)),
)

NAV_LABELS = {
    "Operations overview": "Overview",
    "Overview": "Media usage",
    "Product operations": "Lesson delivery",
    "Learning and engagement": "Learning experience",
    "Money and obligations": "Billing & rights",
}

STYLE = f"""
@font-face{{font-family:Inter;font-style:normal;font-weight:100 900;font-display:swap;
src:url("{FONT_ROUTE}") format("woff2")}}
*{{box-sizing:border-box}}
html,body{{margin:0;height:100%}}
body{{background:{CREAM};color:{NEAR_BLACK};font:14px/1.5 Inter,system-ui,-apple-system,
"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased;font-variant-numeric:tabular-nums}}
a{{color:{NAVY}}}
.frame{{display:flex;min-height:100%}}
.rail{{position:sticky;top:0;height:100vh;width:248px;flex-shrink:0;display:flex;
flex-direction:column;background:{CREAM_ELEVATED};border-right:1px solid rgba(43,43,47,.06);
padding:22px 14px}}
.brand{{display:flex;align-items:center;gap:8px;padding:0 8px}}
.brand img{{height:22px;width:auto;display:block}}
.badge{{border-radius:5px;background:rgba(59,63,110,.1);padding:3px 7px;font-size:10.5px;
font-weight:600;letter-spacing:.04em;color:{NAVY};text-transform:uppercase}}
.rail nav{{margin-top:28px;display:flex;flex-direction:column;gap:2px;overflow-y:auto}}
.rail nav{{flex:1;min-height:0;overscroll-behavior:contain}}
.nav-group{{margin:0 0 12px}}
.nav-group:last-child{{margin-bottom:0}}
.nav-group h2{{font-size:10.5px;font-weight:650;line-height:1.5;letter-spacing:.06em;
text-transform:uppercase;color:{VIOLET_TEXT};margin:0;padding:10px 12px 5px}}
.rail nav a{{position:relative;display:flex;align-items:center;gap:13px;min-height:44px;
padding:9px 12px;border-radius:10px;text-decoration:none;font-size:14.5px;font-weight:500;
color:rgba(43,43,47,.76);letter-spacing:-.005em;transition:background-color 130ms ease-out}}
.rail nav a:hover{{background:rgba(59,63,110,.05)}}
.rail nav a[aria-current=page]{{background:rgba(59,63,110,.08);font-weight:600;color:{NEAR_BLACK}}}
.rail nav a[aria-current=page]::before{{content:"";position:absolute;left:0;top:9px;
bottom:9px;width:3px;border-radius:99px;background:{VIOLET}}}
.rail nav svg{{width:22px;height:22px;flex-shrink:0;fill:none;stroke:currentColor;
stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}}
.rail nav a[aria-current=page] svg{{color:{NAVY}}}
.rail footer{{margin-top:auto;flex-shrink:0;padding:14px 12px 0;
border-top:1px solid rgba(43,43,47,.08);
font-size:12.5px;color:{VIOLET_TEXT}}}
.skip-link{{position:fixed;top:8px;left:8px;z-index:10;padding:8px 12px;border-radius:8px;
background:#fff;color:{NAVY};transform:translateY(-180%);font-weight:600}}
.skip-link:focus{{transform:translateY(0)}}
main{{flex:1;min-width:0;padding:32px 40px 64px;max-width:1280px}}
header.page{{display:flex;flex-wrap:wrap;gap:16px 24px;align-items:flex-end;
justify-content:space-between;margin-bottom:28px}}
h1{{font-size:26px;line-height:1.2;font-weight:650;letter-spacing:-.02em;margin:0;color:{NAVY}}}
.lede{{margin:6px 0 0;color:{VIOLET_TEXT};max-width:640px}}
h2{{font-size:17px;font-weight:620;letter-spacing:-.01em;margin:0 0 4px;color:{NEAR_BLACK}}}
.sub{{margin:0 0 16px;color:{VIOLET_TEXT};font-size:13px}}
.period{{display:flex;flex-wrap:wrap;gap:8px;align-items:center}}
.chips{{display:flex;background:{CREAM_ELEVATED};border-radius:10px;padding:3px}}
.chips a{{padding:6px 12px;border-radius:8px;text-decoration:none;color:rgba(43,43,47,.76);
font-weight:500;font-size:13px}}
.chips a[aria-current=true]{{background:#fff;color:{NAVY};font-weight:600;
box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.period form{{display:flex;gap:6px;align-items:center}}
.period label{{font-size:12px;color:{VIOLET_TEXT}}}
input,select,button{{font:inherit;font-size:13px;padding:7px 9px;
border:1px solid rgba(59,63,110,.25);border-radius:8px;background:#fff;color:{NEAR_BLACK}}}
button{{background:{NAVY};color:{CREAM};border-color:{NAVY};font-weight:600;cursor:pointer;
padding:7px 14px}}
button:hover{{background:#2f325a}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;
margin-bottom:28px}}
.tile{{background:{CREAM_ELEVATED};border-radius:14px;padding:16px 18px}}
.tile .k{{font-size:12.5px;font-weight:550;color:{VIOLET_TEXT}}}
.tile .v{{font-size:28px;font-weight:650;letter-spacing:-.02em;color:{NAVY};line-height:1.25;
margin-top:4px}}
.tile .v small{{font-size:16px;font-weight:600;color:{NAVY}}}
.tile .d{{font-size:12.5px;color:rgba(43,43,47,.72);margin-top:2px}}
.tile.warn .v{{color:{FAILURE_TEXT}}}
.card{{background:#fff;border:1px solid rgba(43,43,47,.06);border-radius:14px;
padding:20px 22px;margin-bottom:22px;min-width:0;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
.grid2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:22px}}
.grid2 .card{{margin-bottom:0}}
.grid2+.card,.grid2+.grid2{{margin-top:22px}}
.note{{background:rgba(154,156,203,.16);border-left:3px solid {VIOLET};border-radius:8px;
padding:10px 14px;margin:0 0 22px;color:{NEAR_BLACK};font-size:13px}}
.note.warn{{background:rgba(194,112,61,.1);border-left-color:{FAILURE}}}
.legend{{display:flex;flex-wrap:wrap;gap:14px;margin:4px 0 10px;font-size:12.5px;
color:rgba(43,43,47,.8)}}
.legend i{{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;
vertical-align:-1px}}
svg.chart{{display:block;width:100%;height:auto;overflow:visible}}
svg.chart text{{font:11px Inter,system-ui,sans-serif;fill:rgba(43,43,47,.62)}}
svg.chart rect.bar:hover{{opacity:.8}}
.scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid rgba(43,43,47,.07);
white-space:nowrap;vertical-align:top}}
.w{{white-space:normal;display:inline-block;min-width:150px;max-width:260px}}
th{{font-size:11.5px;font-weight:600;letter-spacing:.03em;text-transform:uppercase;
color:{VIOLET_TEXT};border-bottom-color:rgba(43,43,47,.14)}}
th a{{color:inherit;text-decoration:none}}th a:hover{{color:{NAVY}}}
td.n,th.n{{text-align:right}}
tbody tr:hover{{background:rgba(237,232,220,.5)}}
.meter{{display:inline-block;width:80px;height:6px;border-radius:99px;background:{CREAM_INSET};
vertical-align:middle;margin-right:8px;overflow:hidden}}
.meter b{{display:block;height:100%;border-radius:99px;background:{FAILURE}}}
.pill{{display:inline-block;padding:2px 8px;border-radius:99px;font-size:12px;font-weight:550;
background:{CREAM_INSET};color:{NEAR_BLACK}}}
.pill.good{{background:rgba(59,63,110,.1);color:{NAVY}}}
.pill.bad{{background:rgba(194,112,61,.16);color:{FAILURE_TEXT}}}
.muted{{color:rgba(43,43,47,.6)}}
details.table summary{{cursor:pointer;font-weight:600;color:{NAVY}}}
summary{{cursor:pointer;font-weight:600;color:{NAVY};padding:5px 0}}
details[open]>summary{{margin-bottom:10px}}
dl.kv{{display:grid;grid-template-columns:minmax(180px,max-content) 1fr;gap:0;margin:0}}
dl.kv dt,dl.kv dd{{margin:0;padding:9px 0;border-bottom:1px solid rgba(43,43,47,.07)}}
dl.kv dt{{color:{VIOLET_TEXT};padding-right:24px}}
dl.kv dd{{word-break:break-all}}
form.stack{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;
align-items:end}}
form.stack label{{display:grid;gap:5px;font-size:12.5px;color:{VIOLET_TEXT};font-weight:550}}
form.stack fieldset{{grid-column:1/-1;border:0;padding:0;margin:0;display:grid;gap:6px}}
form.stack fieldset label{{display:flex;gap:8px;align-items:center;color:{NEAR_BLACK};
font-weight:450;font-size:13px}}
.result{{font-size:30px;font-weight:650;color:{NAVY};letter-spacing:-.02em}}
/* Health tables favour readable evidence over unbroken technical values. */
.health-view .scroll{{border:1px solid rgba(59,63,110,.1);border-radius:10px}}
.health-view table{{table-layout:fixed;min-width:660px}}
.health-view th,.health-view td{{white-space:normal;overflow-wrap:anywhere;padding:13px 14px}}
.health-view th{{text-transform:none;letter-spacing:0;font-size:12px;background:#f8f7f3}}
.health-view td{{line-height:1.6}}
.health-view td:first-child{{font-weight:600}}
.health-view tbody tr:nth-child(even){{background:rgba(247,241,230,.35)}}
.health-view #services th:nth-child(1){{width:18%}}
.health-view #services th:nth-child(2){{width:17%}}
.health-view #services th:nth-child(3){{width:29%}}
.health-view #guide th:first-child{{width:20%}}
.health-view #guide th:last-child{{width:28%}}
.health-view th.n{{width:9%}}
@media (min-width:600px) and (max-width:1100px){{
.health-view .tiles{{grid-template-columns:repeat(2,minmax(0,1fr))}}
}}
@media (max-width:599px){{
.attention-list li{{flex-direction:column;gap:8px}}
}}
.health-view .tile .v{{font-size:23px}}
.cell-note{{display:block;font-size:12px;color:{VIOLET_TEXT};margin-top:4px;font-weight:400}}
.status{{display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border-radius:6px;
font-size:12px;font-weight:600;line-height:1.4;background:#f0f0f4;color:#545466}}
.status i{{width:6px;height:6px;border-radius:50%;background:currentColor;flex-shrink:0}}
.status.healthy{{background:#edf5ef;color:#28613c}}
.status.critical{{background:#fbecea;color:#a0312b}}
.status.warning{{background:#fff3dc;color:#805311}}
.status.info{{background:#eeeef7;color:{NAVY}}}
.snapshot-bar{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;
gap:12px;padding:14px 0;margin-bottom:12px;color:{VIOLET_TEXT};font-size:12.5px}}
.refresh{{border:1px solid rgba(59,63,110,.2);border-radius:8px;padding:7px 12px;
font-weight:600;text-decoration:none}}
.section-nav{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:24px}}
.section-nav a{{background:{CREAM_ELEVATED};border-radius:7px;padding:6px 10px;
text-decoration:none;font-size:12px;font-weight:550}}
.attention-list{{list-style:none;padding:0;margin:0}}
.attention-list li{{display:flex;align-items:flex-start;gap:14px;padding:14px 0;
border-bottom:1px solid rgba(59,63,110,.1)}}
.attention-list li:last-child{{border:0}}
.attention-list .status{{min-width:112px;justify-content:center}}
.attention-list p{{margin:4px 0 0;color:{VIOLET_TEXT};font-size:13px}}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible,
.scroll:focus-visible{{outline:3px solid {NAVY};
outline-offset:3px}}
[id]{{scroll-margin-top:20px}}
@media (max-width:900px){{
.frame{{flex-direction:column}}
.skip-link{{position:static;display:inline-block;transform:none;margin:12px 14px 0}}
.rail{{position:static;height:auto;width:auto;padding:14px}}
.rail nav{{flex-direction:row;flex-wrap:wrap;margin-top:12px}}
.nav-group{{flex:1 1 190px;min-width:0;margin-bottom:6px}}
.nav-group h2{{padding-top:8px}}
.rail nav a{{height:auto;min-height:44px;padding:8px 12px}}
.rail nav a span{{overflow-wrap:anywhere}}
.rail footer{{display:none}}
main{{padding:22px 18px 48px}}
.grid2{{grid-template-columns:1fr}}
.period form{{flex-wrap:wrap}}
input,select{{max-width:100%}}
}}
@media (max-width:480px){{
.rail nav{{display:grid;grid-template-columns:minmax(0,1fr)}}
.nav-group{{margin:0}}
.nav-group h2{{padding-top:12px}}
.nav-group a{{font-size:14px}}
.card{{padding:16px}}
}}
@media print{{.skip-link,.rail,.period{{display:none}}
main{{padding:0}}.card{{box-shadow:none}}}}
"""


STYLE += (Path(__file__).parent / "assets" / "dashboard.css").read_text(encoding="utf-8")


def icon(paths: str) -> str:
    return f'<svg viewBox="0 0 24 24" aria-hidden="true">{paths}</svg>'


def period_bar(period: Period, path: str, actions: str = "") -> str:
    today_last = period.last
    chips = []
    for days in PRESETS:
        first = today_last - timedelta(days=days - 1)
        current = "true" if period.days == days else "false"
        href = BASE + path + Period(first, today_last).query()
        chips.append(f'<a href="{escape(href)}" aria-current="{current}">{days} days</a>')
    return (
        '<div class="period report-filter-bar">'
        f'<strong class="period-label">{escape(period.label())} · UTC</strong>'
        '<div class="filter-actions"><details class="filter-'
        'drawer"><summary>Change filters</summary>'
        f'<form method="get" action="{escape(BASE + path)}">'
        '<label>From<input type="date" name="from" '
        f'value="{period.first.isoformat()}" required></label>'
        '<label>Until<input type="date" name="until" '
        f'value="{period.last.isoformat()}" required></label>'
        f'<div class="chips date-presets" aria-label="Period">{"".join(chips)}</div>'
        '<button type="submit">Apply filters</button></form></details>' + actions + "</div></div>"
    )


def page(
    *,
    active: str,
    title: str,
    lede: str,
    body: str,
    period: Period | None,
    tracking_since: str | None = None,
    show_period: bool = True,
    toolbar_actions: str = "",
    navigation_scope: dict[str, object] | None = None,
) -> str:
    pages = {label: (path, paths) for label, path, paths in PAGES}
    groups = []
    family = (
        "Product operations"
        if active in {"Images", "Audio", "Assets"}
        else "Learning outcomes"
        if active == "Learning and engagement"
        else "Money and obligations"
        if active in {"Overview", "Lesson costs", "Invoice comparison", "Narration rate"}
        else active
    )
    for index, (heading, labels) in enumerate(NAV_GROUPS):
        links = []
        for label in labels:
            path, paths = pages[label]
            scoped_pages = {
                "Operations overview",
                "Learning outcomes",
                "Learning and engagement",
                "Product operations",
                "Money and obligations",
                "Term report",
            }
            scope = (
                {
                    key: str(value)
                    for key, value in (navigation_scope or {}).items()
                    if key in {"route", "schoolId", "classId"}
                    and value is not None
                    and value != "all"
                }
                if label in scoped_pages
                else {}
            )
            href = BASE + path + (period.query(**scope) if period else "")
            current = ' aria-current="page"' if label == active else ""
            if label != active and label == family:
                current += ' data-active-section="true"'
            links.append(
                f'<a data-report-link href="{escape(href)}"{current}>{icon(paths)}<span>'
                f"{escape(NAV_LABELS.get(label, label))}</span></a>"
            )
        heading_id = f"nav-group-{index}"
        group_class = "nav-group primary-navigation" if index == 0 else "nav-group"
        groups.append(
            f'<section class="{group_class}" aria-labelledby="{heading_id}">'
            f'<h2 id="{heading_id}">{escape(heading)}</h2>{"".join(links)}</section>'
        )
    library_active = active not in NAV_GROUPS[0][1]
    library_context = (
        f' data-current-report="{escape(NAV_LABELS.get(active, active))}"' if library_active else ""
    )
    navigation = (
        groups[0]
        + f'<details class="report-library"{library_context}><summary>All reports</summary>'
        '<div class="report-library-groups">' + "".join(groups[1:]) + "</div></details>"
    )
    path = next(path for label, path, _ in PAGES if label == active)
    bar = period_bar(period, path, toolbar_actions) if period and show_period else ""
    since = f"<div>Tracking since {escape(tracking_since)}</div>" if tracking_since else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{escape(title)} · Nevo ops</title><style>{STYLE}</style>
<script defer src="{SCRIPT_ROUTE}"></script></head>
<body><a class="skip-link" href="#main-content">Skip to report</a>
<div class="frame"><aside class="rail" aria-label="Operations dashboard">
<div class="brand"><img src="{LOGO_ROUTE}" alt="Nevo" width="69" height="22">
<span class="badge">Operations</span></div>
<nav aria-label="Report navigation">{navigation}</nav>
<footer><div>Operations</div>{since}<div>Times in UTC. Costs shown are estimates.</div></footer>
</aside><main id="main-content" tabindex="-1"><header class="page"><div><h1>{escape(title)}</h1>
<p class="lede">{lede}</p></div>{bar}</header>{body}</main></div></body></html>"""

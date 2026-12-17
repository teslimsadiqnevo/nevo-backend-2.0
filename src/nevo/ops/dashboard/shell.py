"""The frame every dashboard page shares: brand, sidebar, period bar."""

from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from urllib.parse import urlencode

BASE = "/api/ops/media-usage/view"
FONT_ROUTE = f"{BASE}/assets/inter-latin.woff2"
LOGO_ROUTE = "/email-assets/nevo-logo.png"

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
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; font-src 'self'; "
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
        "Overview",
        "",
        '<rect x="3" y="3.5" width="7" height="7" rx="1.6"/><rect x="14" y="3.5" width="7" '
        'height="7" rx="1.6"/><rect x="3" y="13.5" width="7" height="7" rx="1.6"/>'
        '<rect x="14" y="13.5" width="7" height="7" rx="1.6"/>',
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
.rail nav a{{position:relative;display:flex;align-items:center;gap:13px;height:44px;
padding:0 12px;border-radius:10px;text-decoration:none;font-size:14.5px;font-weight:500;
color:rgba(43,43,47,.76);letter-spacing:-.005em;transition:background-color 130ms ease-out}}
.rail nav a:hover{{background:rgba(59,63,110,.05)}}
.rail nav a[aria-current=page]{{background:rgba(59,63,110,.08);font-weight:600;color:{NEAR_BLACK}}}
.rail nav a[aria-current=page]::before{{content:"";position:absolute;left:0;top:9px;
bottom:9px;width:3px;border-radius:99px;background:{VIOLET}}}
.rail nav svg{{width:22px;height:22px;flex-shrink:0;fill:none;stroke:currentColor;
stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}}
.rail nav a[aria-current=page] svg{{color:{NAVY}}}
.rail footer{{margin-top:auto;padding:14px 12px 0;border-top:1px solid rgba(43,43,47,.08);
font-size:12.5px;color:{VIOLET_TEXT}}}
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
padding:20px 22px;margin-bottom:22px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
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
@media (max-width:900px){{
.frame{{flex-direction:column}}
.rail{{position:static;height:auto;width:auto;padding:14px}}
.rail nav{{flex-direction:row;flex-wrap:wrap;margin-top:12px}}
.rail nav a{{height:38px}}
.rail footer{{display:none}}
main{{padding:22px 18px 48px}}
.grid2{{grid-template-columns:1fr}}
}}
@media print{{.rail,.period{{display:none}}main{{padding:0}}.card{{box-shadow:none}}}}
"""


def icon(paths: str) -> str:
    return f'<svg viewBox="0 0 24 24" aria-hidden="true">{paths}</svg>'


def period_bar(period: Period, path: str) -> str:
    today_last = period.last
    chips = []
    for days in PRESETS:
        first = today_last - timedelta(days=days - 1)
        current = "true" if period.days == days else "false"
        href = BASE + path + Period(first, today_last).query()
        chips.append(f'<a href="{escape(href)}" aria-current="{current}">{days} days</a>')
    return (
        '<div class="period">'
        f'<div class="chips" aria-label="Period">{"".join(chips)}</div>'
        f'<form method="get" action="{escape(BASE + path)}">'
        f'<label>From <input type="date" name="from" value="{period.first.isoformat()}" '
        "required></label>"
        f'<label>to <input type="date" name="until" value="{period.last.isoformat()}" '
        "required></label>"
        '<button type="submit">Show</button></form></div>'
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
) -> str:
    links = []
    for label, path, paths in PAGES:
        href = BASE + path + (period.query() if period else "")
        current = ' aria-current="page"' if label == active else ""
        links.append(f'<a href="{escape(href)}"{current}>{icon(paths)}<span>{label}</span></a>')
    path = next(path for label, path, _ in PAGES if label == active)
    bar = period_bar(period, path) if period and show_period else ""
    since = f"<div>Tracking since {escape(tracking_since)}</div>" if tracking_since else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{escape(title)} · Nevo media</title><style>{STYLE}</style></head>
<body><div class="frame"><aside class="rail" aria-label="Media dashboard">
<div class="brand"><img src="{LOGO_ROUTE}" alt="Nevo" width="69" height="22">
<span class="badge">Ops</span></div>
<nav>{"".join(links)}</nav>
<footer><div>Media usage</div>{since}<div>Times in UTC. Costs are estimates.</div></footer>
</aside><main><header class="page"><div><h1>{escape(title)}</h1>
<p class="lede">{lede}</p></div>{bar}</header>{body}</main></div></body></html>"""

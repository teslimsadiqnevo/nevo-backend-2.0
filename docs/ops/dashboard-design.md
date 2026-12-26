# Operations dashboard design

Design direction, updated 26 December 2026. Uses the installed [Frontend Design skill](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md).

The audience is Nevo staff trying to understand delivery, learning evidence and billing, then diagnose a problem. The first screen must orient them across those subjects. Media spend is a drill-down rather than the dashboard's home.

## Visual system

- Navigation navy `#22274a`: a stable workspace boundary, preserving Nevo's identity.
- Canvas `#f4f6fa` and white `#ffffff`: separate the workspace from evidence surfaces.
- Ink `#20273b` and secondary slate `#5c6a7f`: readable body text and supporting information.
- Teal `#147d73`: confirmed observed success; amber `#a15c16` for investigation. Unavailable evidence has a separate neutral treatment.
- Use Nevo's bundled Inter deliberately for continuity with the product. Type scale: 32px page titles, 22px section titles, 16px subsection titles, 14px body and controls, 12px supporting labels. Tabular numerals, right-aligned numerical columns and limited line lengths support comparisons.
- Left-aligned content. A dark navigation rail provides the strongest visual accent. The content stays quiet: grouped summary strips, one primary chart, clean evidence tables and expandable methods. Borders separate actual groups; they do not wrap every label in another card.

## Structure

The default screen has one product view, three headline figures and one chart.
The product selector changes only the displayed captured values; it never sums
populations. A school/class cohort starts on the school view. Cross-product
comparisons and source cutoffs remain in separate drawers. A source failure
still produces a visible warning with a direct route to its status.

```text
Five main links      Overview                          Filters / export
All reports          Individual | School | Unattributed
                     Uploads waiting | Age holds | Sessions started
                     Preparation throughput
                     Delivery and access (expand) | Learning activity (expand)
                     Compare products / About this snapshot
```

Five main destinations stay visible: overview, system health, delivery,
learning outcomes, and billing/rights. The report browser holds the other nine
existing destinations, preserving dates and the current secondary-report
context. Every report remains reachable without JavaScript.

Dense report tabs open their first evidence section and any section containing
an existing critical check. The other headings remain visible as expandable
sections. This reduces the number of full tables shown at once while retaining
all loaded rows, local table controls, and unchanged exports. Health summary
figures and the general caveat belong to Overview; other health tabs show the
relevant checks directly, with the attention count retained in navigation.

Filters and supporting methods use right-side drawers. Exports and column
selection use focused dialogs. Escape, backdrop dismissal and focus restoration
remain supported. Wide evidence tables scroll within their container.

## Review against the brief

The previous interface put media usage at the entrance and used many equally weighted cards with very small supporting text. This design gives the entrance an operational purpose, groups numbers into comparative strips and raises the reading size. It uses a single navy navigation anchor rather than adding decorative hero content. The source coverage indicator means reports loaded, never system uptime. Work waiting is evidence to inspect, not an automatic incident. Every unknown or withheld value stays unknown, with product populations and currencies kept separate.

The work reuses existing privacy-safe report builders and diagnostics. Existing report URLs, accounting semantics and captured exports stay available. No endpoint telemetry, historical snapshots or learner-level evidence is invented to fill a chart. The overview's report generation time and individual source cutoffs remain distinguishable.

## Verification

The local full suite passed 3,854 tests, with 671 tests skipped because their
external/disposable-database environments were not configured. The focused ops
and compliance checks passed 475 tests, with 15 disposable-database skips. Lint,
formatting and the unchanged mypy baseline passed. This is local validation,
not a deployment record.

Headless Chrome checks covered desktop and 390px mobile layouts, report tabs and
keyboard navigation, search/facets/sorting/pagination, column visibility/reset,
unchanged captured downloads, and native no-script sections. Separate dialog
checks exercised focus containment, Escape and focus restoration, backdrop
closing, mobile drawers, and column reset after a dialog closes. Generated
previews are sample data and do not demonstrate production totals or capacity.

One existing palette guard matched `red` inside the standard CSS accessibility
feature `prefers-reduced-motion`. The guard now matches actual legacy colour
words/tokens and skips generated wheel build copies, retaining the palette
check while allowing reduced-motion support.

## Motion and interaction polish

Motion reinforces a user action: drawers enter/leave in 300ms, dialogs settle in
240ms, the active section marker moves in 260ms, and table changes settle in
130ms. A single 320ms entrance introduces the workspace. Charts reveal once on
first visibility; their numbers stay exact throughout. No status light pulses
and there are no animated counters implying intermediate measurements.

Chart points expose existing aggregate tooltip text on hover and keyboard focus.
Arrow keys move between points with one tab stop per chart. Reduced-motion
preferences disable CSS and JavaScript motion, including a preference changed
while an animation is in progress. All final values, navigation and native
fallbacks remain usable without animation.

Motion checks additionally verified actual drawer entry/exit transitions, final
section-marker alignment, chart tooltip keyboard behaviour, cancellation when
the operating-system preference changes, and zero active animations in
reduced-motion mode on desktop and mobile, including the dialog backdrop.

## Density pass validation

The updated overview was checked at 1440px, 1024px, 768px and 390px. Each initial
view showed three metrics, one chart and no expanded evidence table, with all
fourteen report destinations retained. Browser checks covered product switching,
comparison/source drawers, missing-source warnings, the report browser,
secondary-report context and critical-section expansion. Existing table,
keyboard, captured-download and no-script checks also passed.

## Consistency across every report

All fourteen destinations now share the overview's navigation, spacing, section
controls and supporting dialogs. Product summaries focus on one loaded route,
with three figures and one relevant chart where evidence supports a chart.
Product selection stays consistent between sections within a report. Detailed
cross-product evidence remains available, and exports retain all server-loaded
products; summary tabs do not change export scope. Supported cohort filters
follow sidebar links between product reports, without leaking unsupported filters
into global health or media tools.

System health opens with an assessment, three counts and at most three
prioritised checks. Every additional alert is retained in an explicitly counted
all-checks drawer. Services, Providers, Work queue, Build and Diagnose are separate
sections. Critical service groups expand automatically; methods explain stale,
unknown, configuration-only and worker observations. No uptime, active heartbeat
or successful provider probe is inferred from configuration or historical events.

Legacy media pages use the same period drawer, report tabs and export modal.
Currencies have separate cost views. Images and Audio separate headline activity
from pricing and provider detail. Term captures retain their exact JSON and
Markdown downloads behind Save capture, with compact links into captured sources.
Native details remain the no-script fallback.

Validation used synthetic local fixtures across all fourteen pages at 1440px,
768px and 390px. All section and product switches passed, including shared product
selection, stable section fragments and no document overflow or script exceptions.
Source calculations, accounting boundaries and privacy rules remain unchanged.

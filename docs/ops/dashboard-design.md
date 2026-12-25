# Operations dashboard design

Design direction, 25 December 2026. Uses the installed [Frontend Design skill](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md).

The audience is Nevo staff trying to understand delivery, learning evidence and billing, then diagnose a problem. The first screen must orient them across those subjects. Media spend is a drill-down rather than the dashboard's home.

## Visual system

- Navigation navy `#22274a`: a stable workspace boundary, preserving Nevo's identity.
- Canvas `#f4f6fa` and white `#ffffff`: separate the workspace from evidence surfaces.
- Ink `#20273b` and secondary slate `#5c6a7f`: readable body text and supporting information.
- Teal `#147d73`: confirmed observed success; amber `#a15c16` for investigation. Unavailable evidence has a separate neutral treatment.
- Use Nevo's bundled Inter deliberately for continuity with the product. Type scale: 32px page titles, 22px section titles, 16px subsection titles, 14px body and controls, 12px supporting labels. Tabular numerals, right-aligned numerical columns and limited line lengths support comparisons.
- Left-aligned content. A dark navigation rail provides the strongest visual accent. The content stays quiet: grouped summary strips, one primary chart, clean evidence tables and expandable methods. Borders separate actual groups; they do not wrap every label in another card.

## Structure

```text
Navigation        Operations overview                 Period / product / cohort
                  Source coverage and snapshot time
                  +--------------------------------+--------------------------+
                  | Delivery and access waits      | System diagnosis         |
                  | Metric | Individual | School   | Open current checks      |
                  +--------------------------------+--------------------------+
                  | Preparation throughput         | Investigation shortcuts  |
                  | Recorded date series           | Delivery / access / cost |
                  +--------------------------------+--------------------------+
                  Activity by product
                  Source cutoffs and limitations (expand)
```

Filter actions use a right-side drawer. Export and column actions use focused
dialogs with keyboard focus containment, Escape, backdrop dismissal and focus
restoration. Methods and source cutoffs open in supporting drawers; large
evidence tables stay in the report. Every surface retains a readable native
fallback when JavaScript or dialog support is unavailable.

Report pages share the same navigation, scale and filter bar. A report's local sections remain visible as tabs. Tables retain local search, categorical filters, numeric sorting, column selection and pagination. Short tables have no unnecessary control bar. The small-screen navigation opens on demand, and wide tables scroll inside their container.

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

# Phase 6: integrated reporting and acceptance

Date: 25 December 2026 (Africa/Lagos).
Status: integration implemented and locally validated for release through CI. Production capacity and unresolved capture/workflow requirements remain open. Confirm the current deployed commit through the release workflow and health endpoint.
Plan: [dashboard expansion](dashboard-expansion-plan.md).

## Implemented integration

- Navigation is grouped into Learning outcomes, Teaching effectiveness, Product operations, Costs and revenue, and System health and obligations. Every previous destination remains available once, with its route and active-page behavior preserved. Term report is added. Mobile wrapping, keyboard focus, skip navigation and desktop scrolling are included.
- `GET /api/ops/term-report`, `/api/ops/media-usage/view/term-report` and `/api/ops/term-report/report.md` capture the four existing learning, teaching, product-operation and money/obligation reports with the same date/route/cohort filters.
- Queries run sequentially on one database session, with a 20-second query deadline and up to five seconds for failed-transaction cleanup. This leaves response headroom below [Heroku's 30-second initial request timeout](https://devcenter.heroku.com/articles/request-timeout). Existing per-source timeouts/row caps remain. Failed cleanup prevents later queries. Partial source failures are explicit; all-source unavailability returns HTTP 503 rather than successful zeros.
- HTML has source drill-downs, definitions, current/capture timestamps, and all 18 specification sections with available evidence and unresolved dependencies. Scalar descriptions render as one observation rather than character rows. Timestamps are normalized for reading while retaining precise ISO values.
- HTML's captured JSON and Markdown downloads use the exact displayed artifact. Fresh HTTP links explicitly produce a new capture. Tests decode the downloaded content and compare it to the rendered capture. The complete JSON retains suppressed aggregate source envelopes, filters, observation windows, definitions and manifest.
- Ops authorization, `no-store`, CSP, error privacy and five-learner suppression are preserved. No learner identities, private text or new collection/write path is introduced.

The manifest records capture ID/version, source start/finish/observation windows, available build metadata and expected schema. Reads are **sequential, not an atomic snapshot**. Expected schema is not a fresh applied-version claim. Archiving the artifact preserves its values; rerunning a live current-state report does not reconstruct those values later.

## Operating and acceptance guidance

See [the operating guide](dashboard-operating-guide.md) for interpretation and diagnosis, and [the acceptance inventory](phase6-acceptance-inventory.md) for every specification section and preserved tool/route.

Loading all sources is not completion of the underlying measurement requirements. Navigation capture, complete intervention/review/slow-source lifecycles, verified effort, historical school payment mode, settlement/refund/transfer/rights evidence, verified credit balances and named-actor incident workflows remain partial or missing as recorded there. No collection flags or legal deadlines are invented to make the matrix green.

## Local validation

- **487 tests passed** across ops reports, architecture guards, retention and payment-reversal integration. The assembler suite includes **29 tests** with real PostgreSQL composition and recovery after intentionally failed SQL. Final API/rendering/navigation checks passed again (**37 tests**) after the coverage presentation fix.
- Existing accounting/privacy, route/date compatibility, missing-versus-zero behavior, source limits, cancellation/deadline recovery, all-source/partial failures, exact capture downloads, escaped labels and matching table columns are covered.
- Browser inspection used isolated headless Chrome profiles with generated local data. Desktop viewport 1440px and mobile viewport 390px each had matching document/viewport widths (no horizontal page overflow). Data tables retain their own scrolling. Native skip navigation reaches the report on mobile. Desktop, mobile-report and mobile-navigation screenshots are in the local validation directory.
- Lint/format and strict type checks cover the new sources. The repository type gate remains at the existing 1,468-error baseline; this is not a claim of a type-error-free repository.
- The isolated PostgreSQL cluster, browser and preview server were stopped/removed after checks. Shared local databases and unrelated workspace changes were left untouched. No production learner/payment records were written.

## Local volume benchmark and limits

Re-run with an explicitly authorized **local** PostgreSQL parent, for example:

```sh
OPS_BENCHMARK_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:PORT/nevo_test \
  .venv/bin/python scripts/benchmark_ops_term_report.py \
  --output output/ops-phase6-validation
```

The script rejects non-local hosts, creates/migrates/seeds a disposable child database, then drops it. It never seeds the parent. Generated artifacts are explicitly labelled validation data, not production.

Dataset: 1,000 learners, 10,000 sessions, 1,000 purchases, 100 lessons, 100 school invoices, 2,000 media observations and 1,000 preparation timings. All four source reports loaded in **1.188 seconds**, with **54 report queries**. Saved evidence is in `output/ops-phase6-validation/benchmark.json`, `layout.json`, and the `sample-capture` JSON/HTML/Markdown files.

Warmed basic database reads had a baseline p95 of **1.39ms**; concurrent reads during capture had p95 **17.02ms**, maximum **194.55ms**. This is increased contention/latency, not evidence that reporting cannot affect learners. These probes use a separate pool and are not authenticated learner journeys, production hardware, or an endpoint SLO/load test. Mastery, answer and retention histories are sparse in this dataset. Validate dense histories, real mixed concurrency, pool pressure, ordinary learner endpoints, source caps and larger artifacts before claiming production capacity or full Phase 6 acceptance.

Release preparation reduced the query budget to 20 seconds plus bounded cleanup, below Heroku's initial response window. A rerun with that budget loaded the same-sized dataset in **0.839 seconds / 54 queries**. Basic-read p95 was **0.50ms** before and **16.76ms** during capture (maximum **131.40ms**). This rerun is in `output/ops-phase6-validation/release-budget/`; it retains the same production-capacity limitations. Budget/recovery, API, rendering and navigation checks are rerun before release, including real PostgreSQL recovery.

The final release-preparation suite passed **67 tests**, including the real PostgreSQL recovery case and the HTTP-budget guard. Lint/format passed on **1,421 Python files** and the existing mypy gate remained at **1,468**.

## Release boundary

Phase 5 was verified live as `97e6e0f`, release v141/schema `0202`. Phase 6 is released separately through CI, adds no migration, and does not silently complete earlier missing sources or authorize a public evaluation report. Generated benchmark artifacts are local validation evidence rather than production records. See [remaining work](remaining-work.md) for the follow-up order.

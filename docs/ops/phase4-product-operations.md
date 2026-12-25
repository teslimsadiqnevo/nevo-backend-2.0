# Phase 4: operational diagnosis and economics

Date: 24 December 2026.
Status: released as `e88c468` plus photo-source fix `cc4e5c0`, live on v140/schema `0202`; CI and direct production verification passed. Capture and integration dependencies remain open.
Plan: [dashboard expansion](dashboard-expansion-plan.md).

## Release verification

[CI run 51658080926](https://github.com/teslimsadiqnevo/nevo-backend-2.0/actions/runs/51658080926) passed its test and deployment jobs: **4,297 passed, 16 skipped**, including migration rollback checks. Heroku release **v138** succeeded on 24 December 2026 with commit **e88c468**.

By direct verification on 25 December (Africa/Lagos), production had advanced to **v139 / b656124**, a descendant including Phase 4 and the paper-work photo route. `/health` returned HTTP 200 with schema `up_to_date`; a read-only production check confirmed revision **20261224_0202**. Phase 4 JSON, HTML and Markdown routes returned HTTP 200 with `no-store`; unauthenticated access returned 401. The previous learning report and System health page remained available.

The upstream photo route added a retained evidence `source`. A compatibility fix now counts only `typed_no_camera` rows as typed submissions. Photo and `no_photo` evidence must not be relabelled as typed, or as skipped work. The photo submission/read/refusal lifecycle remains unavailable in this report.

[Compatibility CI run 51748501052](https://github.com/teslimsadiqnevo/nevo-backend-2.0/actions/runs/51748501052) passed **4,318 tests, 16 skipped**, migration rollback checks and deployment. Heroku release **v140** succeeded on 25 December 2026 with **cc4e5c0**. Direct health, all three Phase 4 report formats, the previous learning report and System health returned HTTP 200; reports used `no-store`, unauthenticated access returned 401, and a read-only schema check confirmed **20261224_0202**. No production learner/payment records were written.

## Deployed surfaces

The ops console gains **Product operations**, alongside every existing page. System health also links to this evidence view. The existing health diagnostics, invoice reconciliation, lesson-cost tools and accounting exports remain available.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/ops/product-operations` | Aggregate source-separated JSON |
| `GET /api/ops/media-usage/view/product-operations` | Readable preparation, accounts, economics and health sections |
| `GET /api/ops/product-operations/report.md` | Downloadable operational evidence summary |

All three require existing platform ops access, return `no-store`, and reuse the UTC date/route/school/class filters. Individual reporting cannot select a school cohort. Queries execute sequentially on one session under a combined 20-second timeout. Each source has a 20,000-row cap: overflow asks for narrower filters rather than publishing incomplete totals. Source errors return unavailable rather than a successful zero-filled report.

No migration, provider request, paid probe, outbound alert or collection-flag change is introduced.

## Preparation and safety

- Report finished preparation runs by retained route and UTC day, ready/failed/cancelled outcomes, repeat runs, invalid timing, nearest-rank p50/p90/p95 and the 90-second comparison.
- The measured interval is a recorded run's start to ready-to-assign outcome. It is not the original upload ingress boundary or proof that all media, practice and reviews are ready. A repeat run is not a new unique prepared lesson.
- Current pending/processing uploads and oldest queue age are independent of the selected history window. A class filter cannot assign school-wide shared uploads to that class; these measures become unavailable.
- Recorded safety blocks and current dispositions of period-created safety events are visible. Blocks are not a retained hold/release lifecycle. Historical failure reasons are unavailable where the timing rows never retained them.
- Typed paper-work evidence remains separate. The later upstream photo workflow retains marked evidence with its source, but this report does not establish complete submitted/read/refused/skipped lifecycle counts. Those values remain unavailable.

## Accounts and waits

- The signup cohort is followed to its first retained qualifying lesson-session start before the observed cutoff. Its elapsed median is a statistical median. This is not completion, verified effort or a reconstructed activation ledger.
- Current learner account state, age-mismatch hold reasons, live consent invitations, outbox state and guardian consent/dormancy waits are separately labelled snapshots.
- Sent outbox state is not inbox delivery or proof a guardian read the message. Superseded/expired invitation handling follows retained workflow state. Missing nomination timestamps do not become a zero-day wait.
- Staff and synthetic/purged learners are excluded. Learner count families use the existing five-person floor, including small complementary categories and duration contributors. Identifiable follow-up remains in existing permission-controlled staff tools; this report exports no contacts or learner identities.

## Costs, providers and credits

- Media estimates stay separated by currency; gateway USD estimates are a separate surface. Their accounting overlap is unresolved, so there is no combined total. Unknown/unpriced observations are shown, not priced at zero.
- Media charge identity follows the first successful charge key across all time, before period/route filters. The existing ledger remains authoritative. Failed/unfinished observations can contribute unknown-price coverage without becoming successful charges.
- Distinct text-parse-completed lessons, learners with recorded lesson starts, and their currently attributed schools provide explicit unit-cost denominators. Period spend divided by activity is an operational ratio, not an individual's bill. Shared school preparation is never multiplied by enrollment.
- Current surviving ownership/context supports attribution; deleted or absent attribution remains unknown. Class cost allocation is unavailable because shared charges lack an exclusive class allocation rule.
- Asset-cache outcomes are grouped by asset type. They are not prompt-cache tokens, and missing eligibility/miss reasons prevent a true eligible-reuse metric.
- Media observations distinguish HTTP attempts/polls, retries, unfinished calls and fixed failure categories. Gateway records distinguish logical successful calls, failures, fallbacks and compliance retries. Fallback is not upstream acceptance. Source latency boundaries remain different; retry counters do not prove an extra bill.
- Terminal deduplicated YarnGPT charged-credit observations and elapsed-window burn are visible where recorded. A verified opening balance/top-up ledger is absent, so exact balance, projected exhaustion and forecast confidence remain unavailable. No balance is reconstructed from generated character counts.
- The upload-only text-cost claim remains unevaluated: summing overlapping text/media surfaces or whole-lesson work would not verify it.

## Health and navigation

- Retained daily database-keepalive writes provide platform-wide coverage and a latest-write age. Missing writes are missing evidence, not measured downtime.
- Latest scheduled-job state/start/finish and seconds since completion are current platform-wide snapshots. They ignore product/cohort filters explicitly. They do not establish per-worker liveness or execution history.
- Deferred media shows current route/school-attributed queue groups, oldest age, expired processing leases and missing leases. Class attribution and historical queue trends remain unavailable. Synthetic/purged creators/requesters and synthetic schools are excluded.
- Endpoint request/error/latency history, per-worker heartbeats and release/log correlations have no durable reporting source yet. Existing build identity and current diagnostics remain on System health.
- No durable screen-open/entry-source stream exists. Screen views, sequences, repeat use, exits, lesson entry points and unused/unreachable screens remain unavailable. Client errors exist as external application logs; API calls are never promoted into screen views.

## How to diagnose with this view

1. Open **System health** for the current process, schema, configuration, provider observations and queue diagnostics. Check timestamps and unknown/stale evidence before deciding the system is healthy.
2. For delayed lessons, compare preparation outcome/day and ready percentiles, then current oldest upload/deferred-media age and processing leases. Separate a failed run from a current backlog and from missing historical evidence.
3. For learners unable to start, compare signup-to-first-lesson coverage with current account holds, live consent waits, outbox failure state and guardian waits. Follow up through the authorized staff tools.
4. For spend changes, compare each currency and gateway/media surface separately, inspect unknown-price coverage and charge deduplication, then examine denominators, recorded reuse and provider failure categories. Reconcile against existing provider invoice tools.
5. For worker incidents, distinguish the global keepalive, latest scheduled-job record and actual worker/process evidence. Use external deploy/log records for correlation until durable endpoint/worker telemetry exists.

## Validation

- **303 ops tests passed**, including the Phase 4 source/API tests and existing reports. Individual source suites include real PostgreSQL queries in isolated disposable databases.
- After the final wording/link changes, the health dashboard and new API/rendering checks passed again (**17 tests**).
- The composed three-source report was also exercised against PostgreSQL and serialized/rendered as JSON, HTML and Markdown.
- Source caps, UTC/future cutoffs, privacy/complements, class attribution gaps, synthetic exclusions, charge identity, terminal credits, fallback semantics, access control, error privacy, filters and table column counts are covered.
- Lint and formatting pass across tracked Python and the new files (**1,401 files** checked for formatting). Targeted strict checks pass; the repository type gate stays at its existing **1,469-error** baseline.
- Existing dependency deprecation warnings remain. No production records were written for validation.
- The isolated temporary PostgreSQL server was stopped and removed; shared local databases were left untouched.

## Open dependencies

Phase 4 is not complete telemetry coverage. Remaining work includes durable pipeline failure/ready boundaries, hold transitions, consent delivery evidence, event-time cost attribution, cache opportunity/miss reasons, provider attempt accounting, an authorized balance/top-up source, endpoint/worker/queue history, release/log correlation and frontend navigation capture. These require source instrumentation or an agreed integration/workflow; the report cannot reconstruct missing history. The client navigation work belongs in the frontend repository.

Phase 3 is released separately. Phase 5 work remains local and is not included in this release.

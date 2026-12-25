# Phase 5: money and obligations

Date: 25 December 2026 (Africa/Lagos).
Status: released as `97e6e0f`, v141/schema `0202`; CI and live deployment verified. Incident writes, missing obligation lifecycle evidence and individual refund policy remain dependencies.
Plan: [dashboard expansion](dashboard-expansion-plan.md).

## Release verification

[CI run 51755901569](https://github.com/teslimsadiqnevo/nevo-backend-2.0/actions/runs/51755901569) passed **4,418 tests, 16 skipped**, migration rollback checks and deployment. Heroku release **v141** succeeded on 25 December 2026. Direct health verification returned HTTP 200, commit **97e6e0f**, schema **up_to_date**; a read-only database check confirmed **20261224_0202**. Phase 5 adds no migration.

Authenticated Phase 5 JSON, HTML and Markdown routes returned HTTP 200 with `no-store`; unauthenticated access returned 401. Product operations and System health remained available. Individual collection remains enabled; school collection and verified focus timing remain disabled. No production learner/payment records were written.

## Implemented surfaces

The console gains **Money and obligations**, preserving every existing page. School product invoices remain separate from the existing provider invoice-comparison tool.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/ops/money-obligations` | Aggregate JSON |
| `GET /api/ops/media-usage/view/money-obligations` | School money, individual entitlement and obligation sections |
| `GET /api/ops/money-obligations/report.md` | Downloadable evidence summary |

All use existing ops authorization and `no-store`, UTC whole-day windows up to 366 days, and route/school/class filters where the source supports them. Individual reporting cannot select a school cohort. Class filters cannot manufacture school-wide financial allocation. Queries are sequential on one session with a combined 20-second timeout and 20,000-row source caps. An oversized report is rejected rather than truncated. Current snapshots may remain large even when the period is narrowed; larger-volume reporting still needs validation/aggregation work.

No payment, refund, collection, rights-request, incident or consent write is performed. No provider request, outbound notice, collection-flag change or new migration is introduced.

## School invoices, payments and reconciliation

- Period invoice issues, transaction creation, successful payment timestamps and reversal timestamps have separate boundaries. Current invoice/payment status is a separately dated snapshot, not reconstructed period-end receivables.
- Invoice amounts and school payment amounts use major currency units; currencies are never converted or combined. Invoice paid/outstanding sums are face values of invoices in those states, not an invented partial-payment net balance or verified settlement.
- Reversals of earlier payments can produce negative period flow. Existing transaction identity and idempotent webhook/reversal behavior remain authoritative. The report reads one row per unique transaction reference, rather than summing webhook events.
- Reconciliation flags paid invoices without matching payments, unpaid invoices with unreversed payments, partial/overpayment, unallocated transactions, school/currency/major-minor mismatches, invalid timing and duplicate provider-reference groups.
- Repeated provider references are investigation flags; distinct transaction rows are not silently merged as though their bank meaning were established. Reported amounts are retained records, not confirmation of bank/provider settlement.
- The separate `BillingLedger` is not added to product invoices without a reconciliation contract.
- School transactions do not retain historical test/live mode. Current Paystack configuration is displayed separately and cannot label those historical records.

## Individual purchases and entitlement

- Checkout-cohort statuses and payment-period activity are separate. Stored `test_mode` splits payment counts and minor-unit currency amounts. There is no combined test/live revenue total. Test purchases are never revenue.
- Current active/lapsed/queued entitlement follows the existing runtime tier and stored calendar-month endpoints, including its current handling of test purchases. Entitlement is not cash received; period counts are not additive learner totals.
- Duplicate join rows are excluded using purchase identity. Existing double-payment flags are reported separately; they do not authorize refunds or remove purchased periods.
- Missing paid timestamps, invalid amounts/periods, unknown settlement, refunds and reversals remain explicit. A school reversal mechanism does not establish individual refund policy or evidence.
- Synthetic/purged learners are excluded. Five-learner suppression covers count families, currencies, modes, tiers, timing gaps and complementary contributors across the report. No provider references, contacts or learner identities are exported.

## Retention, rights and consent

- The latest retention job is a platform-global mutable snapshot, explicitly independent of cohort filters. Its freshness threshold reuses the existing assurance check (26 hours), not a new legal deadline or complete job history.
- Current scheduled/overdue-not-purged counts use retained retention due dates. Receipt creation, completion, retries and validated removal totals are separate evidence. Completed receipts deliberately lose learner linkage; surviving school attribution or unknown attribution is preserved. Class receipt attribution is unavailable.
- Rights reports show retained request types, period-created requests and recorded resolution by cutoff, plus current open state and elapsed wait. A resolution timestamp does not establish acknowledgement, fulfilment or delivery. There is no invented deadline clock or inferred deletion-request workflow.
- Current consent types/states and latest retained withdrawal changes remain separate from actual transfer events. The existing automatic cross-border request setting is read from code. Consent state alone does not prove a transfer occurred.
- Exact acknowledgement, deadline, verified fulfilment and consent-linked transfer evidence remain unavailable where no authoritative source exists.

## Incident register dependency

The repository has school-scoped administrator roles and a shared platform ops credential, but no named platform-operator incident workflow. Technical incident fingerprints and client error logs are not a compliance incident register. Creating records through a shared key with a caller-supplied actor would not establish trustworthy attribution.

Before implementing incident creation/update, define the authorized named operator, access scope, record contents, lifecycle, immutable revision history, correction rules and retention. No statutory notification deadline or escalation policy is invented by this report. `incidentRegister` remains explicitly unavailable; this dependency means Phase 5 is not fully complete.

## Validation

- **422 tests passed** across all ops reports, architecture guards, retention and the existing payment-reversal/scoped-notice integration tests on isolated PostgreSQL 16, after fast-forwarding to upstream `b656124` and migration `0202`.
- Final finance/obligation/API and paper-source compatibility checks passed again: **125 tests**, including real database reads and writes in disposable fixtures.
- After the final presentation changes, all **13 API/rendering checks** passed again.
- The composed three-source report was read from PostgreSQL, serialized as JSON and rendered as HTML/Markdown. Populated table column counts, permissions, filter rejection, current versus historical mode, error privacy and withheld values are checked.
- All five new source modules pass targeted strict type checks. The repository type gate passes at the upstream **1,468-error** baseline. Lint and formatting pass across tracked Python plus new files (**1,414 files** checked for formatting).
- Existing dependency deprecation warnings remain. No production learner/payment records were written for validation. The isolated database server was stopped and removed after final checks; shared local databases were left untouched.

## Integration and release boundaries

Phase 4 was pushed as `e88c468` and passed CI/deployment as release v138. Upstream subsequently deployed `b656124` with paper-work evidence source tagging, migration `0202`, and payment-reversal corrections. This checkout was fast-forwarded to preserve that work. The typed-work source compatibility fix was released separately as `cc4e5c0`, v140, with CI/live checks passed. It excludes photo and `no_photo` records from typed submission counts and does not claim a complete photo lifecycle.

Phase 6 work remains local and separate from this release. Remaining dependencies include authoritative individual refunds/adjustments, historical school payment mode, settlement reconciliation, complete request/transfer lifecycle evidence and controlled incident records. Missing evidence does not silently count as completed Phase 5 work.

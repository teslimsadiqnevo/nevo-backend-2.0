# Ops dashboard expansion plan

Date: 23 December 2026
Status: Phases 2–5 have recorded CI/live verification. Phase 6 integration is implemented and validated for release through CI; confirm the current deployment through the workflow and health endpoint. Production capacity and remaining workflow/evidence dependencies are explicit in [remaining work](remaining-work.md).
Reference: “The ops dashboard, built once”, 23 December 2026, supplied by Teslim. Section numbers below refer to that specification.

## Goal

Extend the existing media operations dashboard into an internal console that can:

1. Produce credible term-level evidence of learning outcomes for the grant report.
2. Explain what the engine did, what evidence it used, and what happened afterwards.
3. Help staff diagnose product, provider, account, financial, and infrastructure issues.

Build on the current dashboard and backend. Keep existing operational tools available while adding the new capabilities. The critical early deadline is collecting evidence before the first school term; the complete interface can arrive incrementally.

This document is an implementation plan, not confirmation that the figures or runtime configuration quoted in the supplied specification have been verified.

## How we will work through this

- Complete one phase at a time, with a reviewable result and evidence against its completion checks.
- Start with Phase 0. Record its findings in a separate repository document before changing schemas or building new screens.
- Update the status table and link the relevant implementation, validation, and remaining limitations at each checkpoint.
- Use small, independently reviewable changes within each phase. Keep schema changes additive where possible and preserve existing API contracts.
- Estimate implementation effort after Phase 0 establishes the data gaps. This is a multi-phase project; dates are not yet committed.

| Phase | Deliverable | Spec coverage | Status |
| --- | --- | --- | --- |
| 0 | Coverage inventory, metric definitions, evidence gaps | All sections | [Inventory delivered](dashboard-evidence-inventory.md); runtime evidence and open definitions explicitly qualified |
| 1 | Missing evidence capture and reporting foundations | Shared requirements | First slice [deployed and verified](mastery-transition-evidence.md): `10a2d6e`, migration `0198`; remaining telemetry pending |
| 2 | Core learning outcomes and school results | 1, 2, 3, 6, 18 | [Deployed and verified](phase2-learning-outcomes.md): `af9d80a`, migration `0201`; data/frontend limitations documented |
| 3 | Explanation of learning and engagement | 4, 5, 7, 8, 9 | [Deployed and verified](phase3-learning-engagement.md): `e89ff51`, release v137/schema `0201` |
| 4 | Expanded operational diagnosis and economics | 10, 11, 12, 13, 16, 17 | [Deployed and verified](phase4-product-operations.md): `cc4e5c0`, release v140/schema `0202`; remaining source dependencies documented |
| 5 | Financial and obligation workflows | 14, 15 | [Deployed and verified](phase5-money-obligations.md): `97e6e0f`, v141/schema `0202`; incident, lifecycle and refund dependencies remain explicit |
| 6 | Integrated term report and release verification | All sections | [Integration implemented and validated](phase6-integrated-report.md); release via CI, with production capacity and missing original evidence/workflows still open |

## Existing features we must preserve

The operational baseline is documented in [Operating the media dashboard](media-dashboard.md). Preserve the following behavior even if navigation or presentation changes:

- Overview, Images, Audio, Assets, Lesson costs, Invoice comparison, Narration rate, and System health remain accessible.
- Date presets and custom periods; selected dates carried between pages; equal-length previous-period comparisons with tracking-coverage warnings.
- Provider/model/operation breakdowns, daily charts, grouped records, and failure reasons.
- Asset references and newly written assets, with their actual scope clearly labelled.
- Per-lesson costs, historical unattributed usage, and recorded spend for deleted lessons.
- Authenticated CSV exports for grouped records, daily totals, and lesson totals; spreadsheet formula protection.
- Provider invoice/net-top-up comparison and the closed-cycle narration rate calculator. These are distinct from the school invoices in section 15.
- Exact observed YarnGPT terminal-job credits, deduplicated independently of estimated synthesis charges; unknown historical credits stay unknown.
- Immutable recorded prices; separately labelled repricing; separate currencies; charge deduplication; unknown costs never represented as zero.
- System health attention summary, service/configuration distinctions, provider failure details, queue age and lease checks, build/schema/infrastructure evidence, and diagnosis guidance.
- Honest evidence timestamps and limitations: recorded worker activity is not a heartbeat; configuration is not proof a service works.
- Ops authentication, no credentials or sensitive payloads in rendered pages, no-store behavior, and existing response protections.
- Backward compatibility for existing dashboard JSON consumers and export routes.

Existing access is sufficient for the current identity-free media dashboard. Before adding learner-level or sensitive records, define and implement the staff permissions and access auditing those views require. Preserve the existing identity-free views while doing so.

## Shared measurement rules

- Split attributable totals into individual and school routes, with both shown alongside the total. Show unknown/unattributed records separately and reconcile them to the total.
- Define each metric's population, denominator, time window, timezone, exclusions, and evidence coverage. Use explicit UTC storage and documented local reporting boundaries.
- Distinguish zero, no evidence, pending follow-up, not applicable, and failed collection.
- Record time and sequence. Current mastery alone cannot establish movement or retention; later snapshots cannot reconstruct missing past events.
- Pair interventions with eligible subsequent outcomes. Preserve repeated interventions and overlapping exposure; do not assign every later improvement to every intervention.
- Describe observational findings as associations. Claims that an intervention caused improvement require a separately defensible evaluation design.
- Use stable concept, level, step, lesson/session, and intervention references plus relevant versions, so material or engine changes do not silently merge incompatible evidence.
- Slow-layer changes retain their supporting cross-session evidence. Define lawful retention and deletion behavior for those links.
- Show aggregate state by default. Restrict identifiable drill-downs and sensitive evidence; published exports must not expose learner identities or unsafe small cohorts.
- Navigation events require evidence of actual screen use; API calls alone do not establish screen views or reading time.

## Phase 0 — Inventory and measurement contract

### Work

1. Map every specification requirement to its model/event, writer, reader, historical availability, and missing fields. Classify each as available, partial, or missing; the existence of a table alone is insufficient.
2. Inspect mastery history, step attribution, decision traces, adaptations, review evidence, learner profiles, accommodation history, lesson sessions, account/consent flows, payments, and the media ledger.
3. Inventory relevant frontend events and identify which repositories need changes for learner controls, navigation, section timing, and school assessment entry.
4. Define the measurement contract: mastery levels/states, first evidence, reached transitions, review windows, intervention follow-up, active learners, activation, abandonment, and comparable school assessments.
5. Establish the existing-feature acceptance checklist above against current routes and behavior.
6. Define staff access boundaries, report aggregation rules, retention requirements, and export permissions before adding sensitive views.
7. Verify the supplied provider-failure and cache-reuse claims using an explicit period, counts, denominators, and expected/ unexpected failure categories. Classify cache misses by eligibility, new content, and reuse opportunity. Record hypotheses separately from confirmed causes.
8. Check configured payment mode and available evidence rather than assuming the specification's live-key claim. Establish how verified YarnGPT balances/top-ups can be supplied.

### Deliverable and completion checks

- A coverage matrix with all 18 sections mapped, including individual and school support.
- A prioritized instrumentation backlog and a list of valid historical backfills versus permanently unavailable history.
- Agreed metric definitions, access boundaries, cross-repository dependencies, and a revised effort estimate.
- Provider/cache observations dated and reproducible, or an explicit access/data limitation.
- Every gap needed before school rollout identified, including events for later phases. No dashboard implementation is required to finish this phase.

## Phase 1 — Evidence capture and reporting foundations

### Work

- Add only the missing events and history established in Phase 0. Cover requirements for later phases now where missing first-term evidence would otherwise be lost.
- Capture relevant route/cohort, concept/level/step, session, actor, engine/content version, timestamps, intervention offer/take/completion, decision evidence, and subsequent outcome references.
- Preserve review scheduling and return evidence, scaffold transitions, accommodation changes, calibration, engagement, and actual navigation events where needed.
- Build shared period/route/cohort filters and reusable reporting queries or rollups. Choose storage and aggregation from measured query needs.
- Make event writes idempotent where retries occur. Bound reporting queries and avoid making analytics collection a new failure point for the learning flow.
- Implement required permissions and safe aggregation/export boundaries before exposing sensitive evidence.
- Backfill only defensible facts; label the start of reliable coverage and any partial routes or clients.

### Completion checks

- Representative individual and school journeys persist the necessary evidence from start through follow-up.
- Meaningful tests cover duplicate delivery, missing attribution, incomplete journeys, version changes, and access boundaries.
- Queries reconcile route subtotals and unknowns; collection gaps are visible.
- Existing dashboard acceptance checks still pass, and schema rollout/rollback behavior is documented.

## Phase 2 — Core outcomes report

Build the specification's first-priority group:

- **Mastery (1):** three levels and four states, movement, first-evidence-to-reached duration, stalled concepts, and learner/class/school/route/time filters. Show censored or still-in-progress journeys honestly.
- **Step attribution (2):** ranked failing steps with attempts and affected learners. Distinguish broad failure patterns from smaller groups using stated thresholds and adequate sample sizes.
- **Interventions (3):** re-teach, alternative ways in, Simplify/Expand/Slower, learner/engine format changes, harder questions, and Ask Nevo. Separate offered, taken, completed, and outcome-observable counts; show subsequent outcomes and pending windows.
- **Spaced return (6):** scheduled/due/taken/missed reviews and observed retention at defined return windows. A learner who has not returned is not counted as a failed retention check.
- **School results (18):** authorized assessment entry/import, validation and corrections, class/term/subject/scale metadata, and comparison with corresponding mastery evidence. Keep external marks distinct from mastery and avoid comparing incompatible assessments.

### Completion checks

- Staff can follow an aggregate finding to its permitted supporting evidence.
- A sample report answers what moved, how long it took, what interventions preceded it, whether it held, and how school marks compare.
- Both routes work; school-only measures are explicitly not applicable to individual learners.
- Report counts reconcile with source evidence, including no-evidence and pending cases.
- School assessment writes have authorization, validation, and an audit trail.

## Phase 3 — Explain learning and engagement

- **Affect (4):** frustration, confusion, and boredom, response taken, and subsequent outcomes. Exclude anxiety. Show whether boredom led to both reduced scaffolding and increased challenge, then whether engagement continued.
- **Scaffolds/accommodations (5):** support over sessions, mastery after fading, accommodations established/withdrawn, duration, and the cross-session evidence supporting each change.
- **Calibration (7):** expected versus reached and change in the gap, with a consistent scale and eligible population.
- **Reading (8):** reading-related evidence separately from concept mastery.
- **Engagement (9):** lesson/section duration, first correct answer, starts/completion, drop-off, and return intervals. Define idle/background handling rather than treating an open screen as active study.

### Completion checks

- Each intervention or engine response has a linked outcome view and clear incomplete-follow-up handling.
- Staff can explain a learner/cohort trend using evidence across sessions rather than a current profile snapshot.
- Duration and abandonment rules are documented and verified against representative journeys.

## Phase 4 — Operational diagnosis and economics

- **Pipeline (10):** route/day preparation totals, failure reasons, oldest waiting upload, upload-to-ready percentiles/distribution against 90 seconds, safety hold disposition, and paper-photo submitted/read/refused/skipped states.
- **Accounts (11):** signup-to-first-lesson funnel, consent delivery/pending age, guardian waits, held accounts and reasons. Identifiable follow-up is permission-controlled.
- **Costs (12):** extend all existing tools with route attribution, unit costs per prepared lesson/active learner/school, and cache reuse by asset type. Evaluate the text-model upload-cost claim with explicit inclusion rules, keeping shared school preparation costs from being multiplied per learner.
- **Credits (12):** verified opening balance/top-ups plus observed charged credits, reconciliation, burn rate and projected exhaustion. Use an authorized provider balance integration if available, otherwise an audited manual source. Show missing usage and forecast confidence; estimates alone cannot establish an exact balance.
- **Providers (13):** accepted/failed calls by reason and provider latency. Separate retry attempts from actual additional billable charges and respect existing charge deduplication.
- **System health (16):** retain current diagnostics. Add endpoint errors/latency, worker heartbeats, queue trends, and deploy/log correlations where Phase 0 identifies evidence gaps. Scope any paid probes or outbound alerts separately.
- **Navigation (17):** actual screen sequences, repeat use, exits, lesson entry points, and unreachable/unused screens by route, with collection coverage shown.

### Completion checks

- The full existing-feature checklist still passes.
- Staff can distinguish upstream provider failure, stalled processing, consent/account blockage, and lack of evidence.
- Route totals, money, credits, and retry accounting reconcile without mixing currencies or inventing historical attribution.
- Payment mode and health/configuration states come from current evidence, not fixed copy.

## Phase 5 — Money and obligations

- **Obligations (14):** retention job last run and removals, transfer/consent evidence, withdrawal and deletion request status and clocks, and an incident record with controlled create/update access and history.
- **Money (15):** school invoices raised/paid/outstanding, Paystack payments/reversals, and individual purchased/active/lapsed months. Show test/live mode explicitly and reconcile to payment records and existing entitlement rules.
- Use existing business rules and authoritative ledgers. Any missing lifecycle, obligation deadline, or invoicing workflow must be specified before implementation; the dashboard must not invent policy.
- Keep operational views read-only where possible. Separate intentional writes such as incident updates and assessment entry with authorization and audit history.

### Completion checks

- Clocks use defined obligations and real timestamps; incomplete evidence stays visible.
- Duplicate/out-of-order payment updates and reversals do not inflate totals or incorrectly change entitlements.
- Sensitive records and writes have appropriate staff permissions and audit history.
- School invoicing and provider invoice comparison remain distinct and both accessible.

## Phase 6 — Integrated report and release

### Work

- Organize navigation into Learning outcomes, Teaching effectiveness, Product operations, Costs and revenue, and System health and obligations. Keep existing tools discoverable and old routes compatible.
- Produce a reproducible term report with cohort/route filters, measurement definitions, coverage dates, denominators, limitations, and privacy-safe exports.
- Normalize tables, labels, state badges, timestamps, empty/error/loading states, and evidence drill-downs across sections.
- Verify performance with representative reporting volumes and confirm reporting does not disrupt learner requests.
- Add staff operating guidance for interpreting findings, diagnosing issues, reconciling accounts, and handling missing evidence.

### Completion checks

- All 18 specification sections have a verified deliverable or an explicitly recorded unresolved dependency; unresolved requirements do not silently count as complete.
- Existing features remain available and accounting/security invariants hold.
- Relevant tests and CI pass for the final changes. Deployment/build identity is verified after an authorized release.
- A sample term report can be reproduced from recorded evidence; observational findings are not presented as causal proof.
- Remaining production-only checks, external access needs, and measurement limitations are written down.

## Immediate next step

Phase 0 produced [the evidence inventory](dashboard-evidence-inventory.md), covering all 18 sections, the preservation baseline, historical limits, measurement definitions, and prioritized gaps. Phase 1 subsequently identified the current production database and collection flags; the specification's provider/cache figures remain unverified.

Phase 1 verified the current deployment/database and route-specific flags and adds transactional mastery-transition evidence as its first slice; see [the implementation and rollout notes](mastery-transition-evidence.md). Individual collection is enabled in production, while school collection and verified focus timing remain disabled. The inventory lists the next intervention/evidence lifecycle work, open product definitions and client dependencies. This first slice does not complete the whole phase or enable school collection.

Phase 2 adds the [learning outcomes view, reports and school results workflow](phase2-learning-outcomes.md). It retains all existing ops pages and makes missing lifecycle/history explicit. School result entry is currently a named-staff API rather than a frontend form. Before publishing its reports, validate real cohort/term evidence and complete the remaining capture prerequisites; implementation does not make unrecorded history available.

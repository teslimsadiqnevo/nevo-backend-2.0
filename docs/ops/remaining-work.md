# Work remaining after the dashboard integration

Date: 25 December 2026 (Africa/Lagos).
Scope: missing measurement, operational and workflow evidence—not a claim that the existing reports are unavailable. See the [all-18-sections inventory](phase6-acceptance-inventory.md) for exact sources and limitations and the [operating guide](dashboard-operating-guide.md) for current use.

## 1. Finish capture before the term's evidence is lost

- Give interventions durable identities and record offer, acceptance, application, completion/withdrawal and eligible follow-up, with learner/session/concept/level/version links.
- Keep the supporting cross-session evidence for accommodation/scaffold changes; complete review opportunity, due/rescheduled/taken/missed/pending history.
- Define actual question-presentation, active/idle/busy and section boundaries. Keep wall time, client timing and verified effort distinct.
- Add actual frontend screen-open/entry/exit events and a screen inventory, with event IDs, retry/offline deduplication and deployed-client coverage. API traffic is not screen use. Preserve existing device-only raw-signal privacy boundaries.
- Retain event-time route/cohort/content versions and the required access/purge behavior. Current membership cannot reconstruct earlier attribution.

These histories generally cannot be backfilled from current snapshots. Backend and frontend work are both required.

## 2. Validate reporting alongside real learner traffic

- Exercise dense mastery/answer/retention histories, near/over-cap sources and large current snapshots on a production-like dataset.
- Measure learner endpoint latency/errors, DB pool pressure, reporting p50/p95/memory, timeout recovery and large downloads with several report readers running.
- Decide from those results whether large reports need background jobs, pre-aggregation or a separate reporting resource. The local benchmark showed higher concurrent-read latency; it does not prove production capacity.

Keep requests bounded and source failures explicit. Do not extend synchronous requests past the platform timeout to hide slow queries.

## 3. Add durable operational diagnosis

- Persist endpoint request/error/latency trends, per-worker heartbeats, queue history and deploy/log correlations.
- Complete upload-ingress-to-ready boundary/failure history, safety hold/release and photo lifecycle evidence, and account/activation/hold transitions.
- Distinguish outbox sends from actual delivery evidence. Preserve current diagnostics and their timestamps while adding history.

## 4. Finish financial and credit evidence

- Add an authorized provider balance integration or audited opening-balance/top-up ledger before exact balances or exhaustion forecasts.
- Define a non-overlapping text/media accounting contract, event-time attribution, cache eligibility/miss reasons and separately observed upstream retry charges.
- Retain historical school payment mode, reconcile settlement and the separate BillingLedger, and define individual refund/reversal/adjustment policy and records. Existing transaction records are not bank settlement proof.

## 5. Complete controlled obligation workflows

- Define named platform-operator authorization, incident lifecycle, correction/retention rules and immutable actor-attributed revisions before enabling incident writes.
- Capture request acknowledgement, fulfilment/delivery and applicable policy clocks, including an explicit deletion-request path where required.
- Record actual transfers linked to applicable consent. Current consent state and an automatic-request setting are not transfer history.

Use established policy and responsible-owner decisions; do not invent deadlines or convert a shared ops credential into a named actor.

## 6. Finish school readiness and evaluation inputs

- Resolve prerequisites and verify real school journeys before enabling school per-level collection or verified focus timing; both were disabled in the last live check.
- Build the school-console assessment entry/import form over the existing authorized API and collect baseline/end-term marks with correction provenance.
- Define historical enrollment/exam-time comparison evidence, fill missing school prediction capture, and use mature term/cohort data with an evaluation design before making outcome-effect claims.

The UI/reporting integration is available evidence presentation. Remaining source gaps must stay visible until these changes are implemented and verified. Recommended next work is missing event capture and mixed-load validation, followed by the operational, financial and controlled-workflow items above; school-only dependencies can progress separately from individual-product work.

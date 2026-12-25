# Operating the expanded ops dashboard

Date: 25 December 2026 (Africa/Lagos).
Documentation checkpoint: Phases 2–5 have recorded release verification. Phase 5 is live as `97e6e0f`, v141/schema `0202`. Phase 6 navigation and the integrated term report are implemented and validated locally. See the [release notes](phase5-money-obligations.md) and [local integration notes](phase6-integrated-report.md); this guide is not itself a production probe.

## Start with the question and the evidence window

| Question | Open | Read first |
| --- | --- | --- |
| What learning evidence changed? | **Learning outcomes** | Current-state timestamp, collected transition coverage, route/cohort and suppression |
| What support preceded later evidence? | **Learning and engagement** | Recorded response and follow-up eligibility, then missing lifecycle/session links |
| Why is a lesson or account blocked? | **Product operations**, then **System health** | Preparation boundary, current queue age/leases, account/consent waits and provider failure categories |
| Why did recorded usage or spend change? | **Overview**, **Lesson costs**, **Product operations** | Currency, source, unknown prices, charge identity, denominator and tracking coverage |
| Do provider estimates reconcile? | **Invoice comparison**, **Audio**, **Narration rate** | Invoice/net-top-up boundary, retained terminal credits and closed-cycle calculator confirmations |
| What product money and obligations are recorded? | **Money and obligations** | Current versus period state, historical test/live evidence, settlement gaps and actual retained clocks |
| What can be archived for a term? | **Term report** when Phase 6 is released | Source status, capture manifest, cutoffs, definitions and unresolved coverage |

Existing pages remain available at `/api/ops/media-usage/view` and their existing child routes. The proposed navigation groups reorganize discovery; they do not turn the provider invoice-comparison tool into school invoicing or change existing accounting definitions.

The ops views require the platform ops credential through Basic authentication as `ops` or `X-Nevo-Ops-Key`. Keep credentials out of URLs, screenshots and saved artifacts. These aggregate reads do not grant school assessment write authority. Named, school/class-scoped staff use the separate `/api/v1/school-assessments` API for external marks and correction history.

## Read dates, scope and missing values before counts

The report date forms select whole UTC days. `from` is inclusive; the API's upper timestamp is exclusive, following the selected `until` date. The interface's reporting dates are not automatically Africa/Lagos academic-day boundaries. Record the chosen UTC window and the school's term/cohort definition when preparing a term artifact. Filter windows are limited to 366 days.

Historical activity and current snapshots answer different questions. A report for an earlier term can show that term's recorded transitions and today's mastery, queue, account, invoice or entitlement state side by side. A current snapshot is not the state at the selected term end. Read each `asOf`, `snapshotAsOf` or `observedUntil`; a requested future end does not establish elapsed follow-up or future zero activity.

Route/cohort attribution also has a time basis. The transition ledger retains processing-time route/cohort context. Many legacy and current sources use surviving current membership or lesson ownership. They do not reconstruct older enrollment, deleted ownership or an exclusive class allocation of shared school preparation. Keep unattributed records separate and respect an explicitly unavailable class measure.

| Display or source state | Interpretation |
| --- | --- |
| Observed zero | The relevant source/population supports this zero under its definition |
| No evidence / unavailable | No supported measurement is available; this is not zero |
| Too few to report / withheld | Privacy suppression; do not reconstruct the hidden value from totals or other artifacts |
| Pending follow-up / pending marking | The observation is not resolved yet; do not call it failure or overconfidence |
| Awaiting period | The selected window has not elapsed |
| Not applicable / allocation unavailable | The measure does not apply or the requested source cannot support that allocation |
| Source cap / timeout / source failure | The query could not provide a complete result; do not substitute a successful empty report |

Learner-related reports reuse a five-learner floor and conservative complementary suppression. Source units differ: decisions, attempts, transitions, review observations, sessions, receipts and learners are not interchangeable denominators. Do not add overlapping families or route participant counts to invent a unique population. Ops exports contain aggregate evidence rather than learner names, raw answers, private questions or mastery probabilities.

Source caps bound reads rather than silently truncate them. A shorter period may help historical sources, but current invoice/purchase/account snapshots may remain large. Choose an appropriate supported cohort where available. A persistent current-source cap is a reporting-volume dependency, not evidence that activity stopped.

## Interpret learning evidence

**Mastery:** use the existing reached/working/not/no-evidence rules. Current mastery covers observed learner/concept pairs rather than every assigned item. Period movement counts retained eligible transitions; repeated re-attainment can count again. Time-to-reach needs a sufficiently complete first-evidence history. Seeded or censored histories cannot become invented start dates. Collection flags and coverage are part of the finding; the last verified notes enabled individual per-level collection while leaving school collection disabled.

**Step rankings:** compare the retained lesson/segment/question/version groups. The implemented rankings cover calculation and mini-step evidence, not every possible activity. A later correction within the window does not recover a missing first attempt outside it. Broad/subset labels describe observed patterns with adequate participants, not a judgement about a learner or teaching quality.

**Interventions and affect:** recorded offers, accepted options, applied responses, completion and later outcome observations are distinct facts. Follow-up is a same-learner/concept association with the recorded cutoff and eligibility rules. It does not prove causation, and overlapping interventions prevent a universal success rate. Frustration/confusion/boredom markers and learner check-ins remain separate. An offer of harder work is not its application; a later same-concept fade does not prove session-linked scaffold withdrawal. Missing both-response evidence remains unavailable.

**Scaffolds and accommodations:** a later reached check alone does not establish that a previously reached level held after fading. Read the prior same-level baseline and follow-up coverage. Recorded-active accommodation state is current evidence, not proof of current screen delivery. Summary lesson counts do not replace the missing exact session/event manifest supporting a slow-profile change.

**Reviews:** initial learning, a later return, independent recall and supported recall are distinct. The reported week/month delay bands describe observed returns; they are not complete historical scheduled/due/taken/missed opportunities or an evaluation design. No return is not a failed retention check.

**Calibration, reading and effort:** calibration compares a recorded prediction with the highest correctly answered eligible check level in its interval, not the independent-pass sustained mastery threshold. Pending verdicts and absent eligible levelled responses do not establish an excessive prediction. School prediction capture remains missing. Reading estimates are separate from concept mastery and are not clinical diagnoses. Closed-session wall time and client section durations are not verified active study time. Session-start-to-first-correct is not question-presentation latency; offline reconciliation is excluded from that timing. Missing session ends do not prove abandonment.

**External school results:** compare only actual supplied marks with aligned school/class, period, subject, scale, participation and provenance. The assessment API supports named staff, validated entry/import and audited corrections; a school-console form is a separate dependency. Current Nevo mastery is not exam-time mastery reconstructed later. A mark is not a mastery level, and an association is not proof of product effect.

## Diagnose a product issue

1. Open **System health**. Check the responding build/schema, current configuration, unknown/stale evidence and the attention summary. Configured credentials are not a successful service probe. Keep the timestamp of each observation.
2. For delayed lessons, inspect **Product operations** preparation outcomes and ready percentiles, then current upload/deferred-media queue ages and processing leases. The preparation timing is the retained run-start-to-ready-to-assign boundary; it is not upload ingress to all-media-ready. Repeat runs, cancellations, safety review and current waiting work are separate units.
3. For provider trouble, compare source-appropriate failures and latency. Media HTTP observations include polls; gateway rows represent logical requests. Fallback is separate from provider success. Expected YarnGPT credit limits differ from unexpected failures. Retry counters alone do not establish extra billable charges.
4. For stalled workers, distinguish a global daily database keepalive, a latest scheduled-job record and actual worker liveness. Missing daily writes are missing evidence, not measured downtime. Use authorized process and application logs for the missing per-worker, endpoint and deploy/log timeline evidence.
5. For learners unable to start, compare the signup cohort's first retained lesson with current holds, live consent invitations, outbox failures and guardian waits. Sent outbox state is not inbox delivery or reading. Use existing permission-controlled staff tools for identifiable follow-up.
6. For paper work, count only `typed_no_camera` evidence as typed. Photo and `no_photo` are different retained sources; continuing without a photo is not a verdict that the learner skipped work. The report lacks a complete submitted/read/refused lifecycle, even though the newer photo route exists.
7. If the required source is absent, record the coverage gap and the next necessary evidence. API calls and client-error context cannot establish actual screen views, navigation sequences or unused/unreachable screens.

The pages are read-only diagnostics. They do not send paid provider probes, move money, issue external alerts or create incident records.

## Reconcile usage, money and credits

Retain each currency and accounting surface. Media currency estimates and gateway USD estimates have an unresolved overlap boundary and must not be summed into a single bill. Unknown prices/currencies are not free usage. Recorded prices remain immutable; repricing is a separate estimate. Shared school preparation is counted once per retained lesson, not multiplied by enrollment. Unit cost is an operational ratio with an explicit activity denominator, not a particular learner's bill.

Use the original **Invoice comparison** for provider invoices or net top-ups, **Lesson costs** for retained lesson attribution and unknown/deleted-lesson usage, and **Narration rate** for its confirmed closed credit cycle. Asset cache outcomes differ from prompt-cache tokens. Missing eligibility and miss reasons prevent a complete eligible-reuse rate. The upload-only text-cost claim remains unevaluated; whole-lesson or overlapping surfaces cannot verify it.

Exact retained YarnGPT terminal-job credits are deduplicated independently of estimated synthesis charges. They are not an opening balance. Without a verified balance/top-up source, current credit balance and exhaustion forecast remain unavailable. Do not estimate exact credits from characters or add a retry counter as a separate charge.

In **Money and obligations**, school invoice/payment amounts use major currency units. Paid/outstanding invoice sums are face values of invoices in those current states, not a newly calculated partial-payment balance or bank settlement. Period issue, creation, paid and reversal timestamps have different meanings; reversals of old payments can make a later period's recorded flow negative. Investigate reconciliation flags for partial/overpayment, unallocated transactions, school/currency mismatches, invalid money/timing and repeated provider references. A repeated provider reference is not enough to silently merge distinct transactions as though their bank meaning were established.

Individual purchase amounts use minor currency units and stored test/live mode. Test purchases are never revenue. Current Paystack configuration cannot label historical school transactions, whose mode was not retained. Current individual entitlement follows existing stored calendar-month/tier rules, including runtime handling of test purchases; entitlement is separate from cash received. Queued/ended/active period counts are not additive learner totals. Individual refunds/reversals and provider settlement remain unavailable where no authoritative lifecycle exists. School reversals do not supply that individual lifecycle.

## Read obligations without inventing a clock

The retention runner's freshness threshold reuses the existing assurance check. It is not a new statutory deadline. Current due dates and overdue-not-purged state come from retained retention scheduling. Job completion and receipt completion are separate observations. Completed receipts deliberately lose learner linkage, so keep surviving school/unknown attribution rather than reconstructing identities or class history.

Rights-request age, current status and recorded resolution timestamps are available facts. They do not establish acknowledgement, verified fulfilment, delivery or an unrecorded deadline. Withdrawal does not create an inferred deletion-request workflow. Current consent state does not prove an actual cross-border transfer occurred; automatic request state follows the existing setting.

Technical incident fingerprints are not a compliance incident register. A named authorized platform actor, agreed lifecycle, immutable revisions and retention rules remain prerequisites for controlled incident writes. The shared ops credential and a caller-supplied actor name do not establish trustworthy attribution. Treat unavailable incident/transfer/request evidence as a dependency, not “no incidents” or “all obligations complete.”

## Capture and use a term artifact

Phase 6's local work introduces `/api/ops/term-report`, `/api/ops/media-usage/view/term-report` and `/api/ops/term-report/report.md`. Until its release is verified, use the existing separate source reports and retain their cutoffs together. The integrated report is an aggregation layer; it does not create missing capture, enable school collection or fill historical gaps.

For a reporting checkpoint, record the period, route/cohort convention, all filters, generation/capture time, source cutoffs/statuses, definitions, versions/build/schema where provided, exclusions and suppression. Save the captured aggregate artifact with its limitations. A failed or capped source must remain visibly unavailable in the artifact; do not publish a complete-looking set of zeros or sum unrelated sources to replace it.

The archived capture is the reproducible evidence of what was observed at that checkpoint. Re-running the same dates later can legitimately change current-state blocks, current membership, corrections and retained/deleted evidence. A frozen artifact is not a promise that current snapshots can be reconstructed at an arbitrary earlier term end. HTML, JSON and Markdown requested separately can also have different capture times. Use Save captured JSON/Markdown on the HTML report to archive the exact displayed capture; fresh-format links create a new capture. Identify which captured payload is the authoritative term record.

Before describing the artifact as term evidence, read the [18-section acceptance inventory](phase6-acceptance-inventory.md). The presence of a page or a successfully loaded source is not completion of an unimplemented requirement. Describe observed associations and coverage, and retain pending/non-applicable/withheld states in the interpretation.

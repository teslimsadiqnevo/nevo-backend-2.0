# Ops dashboard evidence inventory — Phase 0

Reviewed: 23 December 2026 (Africa/Lagos).
Code baseline: `5f480a0`, plus the working-tree planning document.
Plan: [Dashboard expansion plan](dashboard-expansion-plan.md).
Scope: read-only code/data inspection and documentation; no runtime, schema, feature-flag, or provider changes.

## Assessment

The backend already records substantial learning evidence: marked question attempts, current three-level mastery, review outcomes, session signals, adaptation decisions, scaffold logs, calibration predictions, and accommodation changes. Several school and individual product APIs already read parts of that evidence. Reuse those sources and rules.

The missing layer is a consistent, historically reliable reporting contract linking evidence to route/cohort, mastery movement, intervention exposure, and follow-up. Some requirements also need new product workflows: school assessment results, full navigation telemetry, a managed incident register, and a verified credit balance source. Building pages alone will not close those gaps.

**Recommended first Phase 1 change:** add transactional, versioned mastery-transition evidence alongside the existing marked-attempt writer, with route and cohort context. Verify deployed collection flags and schema first. This unblocks movement, time-to-reach, intervention outcomes, and later retention analysis without replacing the existing mastery engine.

## What was verified and what was not

**Phase 1 follow-up:** [deployment verification and mastery-evidence notes](mastery-transition-evidence.md) identify the current live app/database and verify collection flags. The configured-database observations below remain a historical record of Phase 0's stale checkout database, not current production. The linked follow-up also documents the first additive evidence implementation; it does not make every gap below complete.

Three evidence levels are kept separate throughout:

- **Code available:** a model plus a concrete writer/reader exists in this checkout. This does not prove a deployed environment is collecting it.
- **Data observed:** aggregate SELECTs against the database configured by this checkout, with read-only connections and five-second statement timeouts. No learner records, credentials, or provider payloads were printed.
- **Live deployment verified:** not established in this phase. The configured database is not independently identified as the current deployment, and its observed schema/activity is older than this code.

The local settings resolve to development, with both school and individual per-level collection disabled and focus timing unverified. Local Paystack mode resolves to live, but no selected key is configured. These describe this checkout's settings only; they do not establish deployed behavior or that money is moving.

### Configured database observations

These counts include all records, including any synthetic/test data; they are collection diagnostics, not product outcome statistics.

| Source | Rows observed | Latest checked timestamp | Limitation |
| --- | ---: | --- | --- |
| Media usage events | 853 | 14 Nov 2026 | Current code's `lesson_id` column is absent |
| AI gateway calls | 2,626 | 14 Nov 2026 | No calls in the rolling 30-day query at inspection |
| Lesson question attempts | 508 | 14 Nov 2026 | Current deployment and client coverage unknown |
| Per-level mastery | 0 | None | Empty on this database; not proof of emptiness elsewhere |
| Concept review evidence | 76 | 14 Nov 2026 | Cohort and collection coverage not established |
| Signal events | 7,849 | 14 Nov 2026 | Event types alone do not establish complete client delivery |
| Accommodation changes | 0 | None | Same environment limitation |
| Scheduled job records | 11 | Row creation dates only checked | Job execution freshness was not checked; do not infer it from row creation |
| Decision traces, upload timings, calibration predictions | Not queryable | Not applicable | Corresponding tables absent on this database |

The rolling 30-day media query returned no rows. Therefore the specification's **35% provider failures**, **1% cache reuse**, and **719 generation runs** remain unverified. Do not substitute the stale database's totals for those claims. No paid calls or provider probes were sent.

Before implementation rollout, identify the current API/worker deployment and database, compare Alembic revisions, and read only the relevant collection flags, payment mode, and dated aggregates there. Do not migrate or change the database observed here merely because it is configured locally.

## Coverage matrix

Available means the requested operational view exists. Partial means useful evidence exists but the complete requirement does not. Missing means the requested reporting capability/workflow was not found in the inspected code. Route coverage below is code capability, not verified live collection.

| Spec | Requirement | Coverage | Route/history qualification |
| --- | --- | --- | --- |
| 1 | Mastery and movement | Partial | Both routes have current-state reads; collection gated; full transitions missing |
| 2 | Step attribution | Partial | Calculation/mini-step attempts exist; complete versioned step-level population reporting missing |
| 3 | Interventions and outcomes | Partial | Signals, decisions, support state, attempts exist; consistent exposure/outcome linkage missing |
| 4 | Affect and response | Partial | Adaptation evidence and boredom step-up exist; persisted episode/response/outcome chain incomplete |
| 5 | Scaffolds and accommodations | Partial | Logs/history exist; durable evidence references and subsequent-mastery reporting incomplete |
| 6 | Spaced return and retention | Partial | Current schedules plus review outcomes/snapshots; complete scheduling lifecycle and retention cohorts missing |
| 7 | Calibration | Partial | Individual prediction/outcome history exists; school equivalent and cohort trends missing |
| 8 | Reading separately | Partial | Separate concept/reading state and school reads exist; longitudinal population reporting missing |
| 9 | Engagement and effort | Partial | Sessions, progress, attempts, timing signals exist; reliable active-time/abandonment analytics incomplete |
| 10 | Preparation pipeline | Partial | Upload runs/timings, failure reasons, queues, safety evidence; photo workflow missing |
| 11 | People and accounts | Partial | Account, onboarding, consent outbox, guardian and hold state exist; combined historical funnel missing |
| 12 | Cost and consumption | Partial | Existing media accounting strong; route-wide text/media unit costs and verified balance missing |
| 13 | Provider health | Partial | Media attempts plus gateway summaries; unified failure/latency/retry billing view missing |
| 14 | Obligations | Partial | Retention jobs/receipts and rights/consent records exist; transfer ledger and incident register missing |
| 15 | Money | Partial | School invoice/payment and individual month records exist; platform reconciliation view missing |
| 16 | System health | Available baseline | Existing ops page retained; endpoint trends and per-worker liveness still gaps |
| 17 | Navigation/use | Missing full capability | Lesson signals/Ask Nevo page context are partial clues, not screen-open sequences |
| 18 | School external assessment results | Missing | Internal checks/practice/probes are not school exam-result entry/import |

## Detailed evidence map

Repository links identify the source of each finding. Historical limits describe what these sources can establish if rows were actually collected and retained.

### 1. Mastery

- **Stored:** `StudentConceptMastery` separates reading/concept probabilities; `StudentConceptLevelMastery` stores knowledge/application/analysis probability, practice/pass counts, last answer and `strengthened_at`. See [models](../../src/nevo/db/models/mastery.py).
- **Writer:** [learning runtime](../../src/nevo/intelligence/learning_runtime.py), `apply_level_mastery`, runs from the [marked-answer API](../../src/nevo/api/product_learning.py). Collection requires the route's flag, approved levelled questions, the relevant source, and response timing; it is not automatic for every answer.
- **Reader:** [shared mastery read](../../src/nevo/mastery/read.py), [school APIs](../../src/nevo/api/mastery_read.py), and [individual APIs](../../src/nevo/api/me_mastery.py). Four states are already represented as reached/working/not/absent. Reuse the engine rule rather than introducing dashboard thresholds.
- **History/gap:** current rows are updated in place. `strengthened_at` records the first qualifying strengthening, not all state changes or regressions. [Attempts](../../src/nevo/db/models/product.py) preserve question snapshots, hints, timing, marking-key version and submission time, but do not constitute a complete versioned mastery before/after ledger. No canonical first-evidence/transition history was found.
- **Needed:** versioned transitions, first eligible evidence, prior/new state and probability, exact source attempt, event-time route/cohort and engine/content versions. Separate initial seed, independent evidence and supported evidence.

### 2. Step attribution

- **Stored/writer:** `LessonQuestionAttempt` includes question/segment/source, attempt number, snapshot and verdict; calculation and mini-step questions use the same [answer writer](../../src/nevo/api/product_learning.py). [Paper work](../../src/nevo/paper_work/service.py) also persists typed step marks.
- **Reader:** learner lesson/check responses and returned paper work expose individual results. No population step-failure ranking exists in ops.
- **History/gap:** calculation steps can be distinguished, but question IDs/marks alone do not establish versioned step-level mastery attribution for every supported question type. Old content may have changed; concept IDs are often lesson-scoped.
- **Needed:** explicit stable step identity/version, concept and level attribution, eligible attempts/distinct learners, first-attempt versus eventual outcomes, and sample-aware ranking. Establish comparable material groups before merging steps across lessons/uploads.

### 3. Interventions

- **Stored:** [signals/session state](../../src/nevo/db/models/signal_event.py), `AdaptationDecision`, [decision traces](../../src/nevo/db/models/decision_trace.py), and [Ask Nevo interactions](../../src/nevo/db/models/ask_nevo.py). The [event vocabulary](../../src/nevo/domain/signal_events/vocabulary.py) includes learner controls, modality offers/responses/outcomes, hints, guided questions, and harder-question offers/responses.
- **Writers:** [signal ingestion](../../src/nevo/signal_events/repositories.py), [intelligence decisions](../../src/nevo/api/intelligence.py), [re-teaching state updates](../../src/nevo/intelligence/comprehension.py), and [Ask Nevo](../../src/nevo/api/ask_nevo.py). The ordinary answer writer records subsequent check outcomes. [Check traces](../../src/nevo/harness/trace.py) are explicitly written for individual learners in that answer path, so do not assume identical trace coverage for schools.
- **Readers:** [adaptation log](../../src/nevo/intelligence/adaptation_log_repositories.py), [support history](../../src/nevo/learner_profiles/accommodation_history.py), and learner-facing teaching routes; no combined effectiveness report.
- **History/gap:** session `delivery_state` is mutable; available teaching routes are not proof they were shown or taken. A modality outcome signal is not independently verified mastery. No consistent intervention ID ties all six proposed ways in, offers, uptake, completion, and later mastery together. Talk-through availability must be mapped to an actual reviewed route rather than invented by reporting.
- **Needed:** authoritative intervention lifecycle and actor, offer/accept/apply timestamps, source decision/signal IDs, concept/level/session, eligible follow-up window, and links to later evidence. Retain multiple exposures and label attribution ambiguity.

### 4. Affect and response

- **Stored/writer:** `AdaptationDecision.trigger_signals` persists categories/names/confidence, while [intelligence](../../src/nevo/api/intelligence.py) records selected actions and traces. The [harder-item path](../../src/nevo/intelligence/step_up.py) and ordinary attempt writer support boredom's step-up.
- **Reader:** current adaptation/teaching responses and the adaptation log provide partial explanation, not an episode-to-retention report.
- **History/gap:** raw runtime inference, a retained recommendation, an action applied, and an action actually used are different facts. No complete common affect episode with both scaffold withdrawal and challenge increase plus subsequent engagement/mastery was found.
- **Needed:** link detected frustration/confusion/boredom to decisions, executed responses and follow-up. Exclude anxiety from the new reporting vocabulary. Record no eligible response/held responses honestly.

### 5. Scaffolding and accommodations

- **Stored/writer:** `StudentConceptScaffoldState` and `ScaffoldProblemLog` are written by [learning runtime](../../src/nevo/intelligence/learning_runtime.py) and [scaffold repository](../../src/nevo/intelligence/scaffold_repositories.py). Logs store previous/next intensity, outcome and reason. Some repeated-question outcomes can update an existing log, so they are not an immutable history of every attempt.
- **Stored/writer:** [profile history](../../src/nevo/db/models/learner_profile.py), [accommodation changes](../../src/nevo/db/models/learning_support.py), [post-lesson worker](../../src/nevo/learner_profiles/post_lesson_worker.py), and [history writer](../../src/nevo/learner_profiles/accommodation_history.py). `AccommodationChange` retains added/removed, prompted-by and observed lesson count. [Accommodation analysis](../../src/nevo/intelligence/accommodation_repositories.py) uses verified completed lessons and can read session-level `accommodationEvidence`.
- **Reader:** [support records API](../../src/nevo/api/learning_support_records.py) already exposes active accommodations and history.
- **History/gap:** evidence labels/counts exist; the change row does not retain the exact supporting session/event IDs and inference version. Recomputing a rolling pattern later can produce different evidence. Scaffold logs need direct source-attempt/session references rather than depending on hashed problem IDs for joins.
- **Needed:** immutable per-change evidence manifest, observed period, rule version, prior/new state and reason; join fading to subsequent independent mastery/recall. Preserve lawful deletion behavior for linked evidence.

### 6. Reviews and retention

- **Stored/writer:** `StudentConceptScheduling` keeps the current schedule; [record_session_reviews](../../src/nevo/intelligence/reviews.py) writes `ConceptReviewEvidence` once per learner/concept/session, with recall outcome and a post-update schedule snapshot. Current scheduling is updated in the same flow.
- **Reader:** scheduler/progression and learner next-work/review surfaces use due schedules; review evidence has no complete ops cohort report.
- **History/gap:** snapshots can establish some historical due dates and observed returns. Current `next_review_due` cannot recover every past scheduling/rescheduling opportunity. An evidence row may be an initial lesson, not a spaced return. No complete scheduled/offered/due/taken/missed opportunity ledger was found.
- **Needed:** versioned review opportunities including prior due date/last evidence, target level, reschedule/cancel reason and outcome link. Define elapsed-delay windows before producing week/month retention. Separate absent return, supported recall and independent recall.

### 7. Calibration

- **Stored/writer:** `MeCheckPrediction` and [record_prediction](../../src/nevo/me/calibration.py); [individual API](../../src/nevo/api/me_calibration.py) writes the expected level and prediction time.
- **Reader:** the same service computes history from attempts after each prediction and before the next prediction for that lesson. Existing cases distinguish unanswered from answered-but-no-level-reached.
- **History/gap:** useful individual history already exists. Its outcome means highest correctly answered level, not the independent-pass mastery threshold in section 1. No equivalent school prediction capture or route-wide cohort trend was found.
- **Needed:** preserve this distinction in labels; add aggregation and coverage. School calibration requires its own product capture decision and client work, not a backend-derived guess.

### 8. Reading

- **Stored/writer:** separate reading/concept state, reading/mixed failure attribution, and [mastery engine updates](../../src/nevo/mastery/engine.py).
- **Reader:** [shared mastery read](../../src/nevo/mastery/read.py) exposes a separate reading state and accounts for text density; school mastery views already reuse it.
- **History/gap:** current reading probability/last attribution does not show all previous reading difficulties or changes. These are model-based inferences, not a clinical diagnosis or proof of a cause.
- **Needed:** retain the relevant reading/concept before/after evidence and model version; report population trends with coverage and suitable content/reading-demand groups. Reuse existing state rules.

### 9. Engagement and effort

- **Stored/writer:** `LessonSession` start/end/exit, client completion, `verified_complete_at`; `LessonProgress`; timestamped attempts; time-on-segment, busy/media-failure/break signals. [Signal ingestion](../../src/nevo/signal_events/repositories.py) and [learning API](../../src/nevo/api/product_learning.py) write these. [Away-time handling](../../src/nevo/intelligence/away_time.py) adjusts timing when enabled, but bounded session state is not an unlimited historical event store.
- **Reader:** existing progress/support reads and [transformation metrics](../../src/nevo/transformation_metrics/service.py) already compute selected cohort indicators. Reuse where definitions match.
- **History/gap:** session wall time is not active study time; declared completion is not server-verified completion. Not all client timing is verified. Signal batch events receive server-generated IDs without a stable event deduplication key in the inspected writer, so retry delivery can overcount event-based analytics.
- **Needed:** source/received timestamps, event idempotency, active/idle/busy boundaries, documented inactivity timeout, section exits and entry source. First-correct latency needs a known question presentation time, not only submission time.

### 10. Pipeline

- **Stored:** [UploadJob/UploadTiming](../../src/nevo/db/models/product.py), [parse runs/lessons](../../src/nevo/db/models/content.py), [deferred media](../../src/nevo/db/models/deferred_media.py), and [safety events](../../src/nevo/db/models/safety.py).
- **Writers:** [upload worker](../../src/nevo/content_parsing/upload_worker.py) and [timing recorder](../../src/nevo/content_parsing/upload_eta.py) persist run outcome, route (`for_me`), duration and stage times; cancellation also records timing. Safety review records include reviewer/disposition timestamps.
- **Readers:** upload/status responses, [safety queue](../../src/nevo/api/safety_retention.py), and existing ops media queue diagnostics.
- **History/gap:** good preparation evidence exists where deployed. Define when ready means text ready versus all media/review ready; the 90-second comparison needs one agreed boundary. Photo checks are not implemented by the current [typed-only paper-work route](../../src/nevo/api/paper_work.py); generic gateway image support does not create that product workflow. Refused/skipped photo events therefore cannot be reported today.
- **Needed:** preparation percentile and oldest-wait reporting, retry/cancel/synthetic exclusions and full state linkage. A future photo path must emit lifecycle metadata while obeying [ADR 0009](../adr/0009-paper-work-photos-are-never-stored.md); no image retention for analytics. Preserve typed evidence separately.

### 11. People and accounts

- **Stored:** [users/schools/classes/consent](../../src/nevo/db/models/account.py), [school onboarding](../../src/nevo/db/models/onboarding.py), [invitations/outbox/guardian](../../src/nevo/db/models/consent.py), [age/hold state](../../src/nevo/db/models/consent_assurance.py), and [enrollment history](../../src/nevo/db/models/product.py).
- **Writers/readers:** signup/onboarding/guardian/consent APIs and repositories, [consent worker](../../src/nevo/consent/worker.py), and existing administrative account/consent views. Outbox rows preserve delivery status, attempts, last error and sent time; sent is not proof of inbox delivery or a guardian reading it.
- **History/gap:** current status is not a historical activation/hold transition ledger. School activation and learner activation need distinct definitions. Enrollment changes exist, but event-time cohort reconstruction and archival/deletion coverage need explicit rules.
- **Needed:** aggregate funnel, first qualifying lesson, activation timestamp/definition, hold transition history, outstanding consent/guardian age, and restricted identifiable follow-up. Exclude staff, synthetic accounts, expired/superseded invitations as appropriate.

### 12. Cost and consumption

- **Stored/writer:** [media ledger](../../src/nevo/db/models/media_usage.py), [metering/report builder](../../src/nevo/ops/media_usage.py), and [AI gateway audit](../../src/nevo/ai_gateway/repositories.py). Media has per-attempt metadata, currency/price snapshot, charge key, lesson ID and terminal job credits. Gateway rows have text-token estimates and lesson/upload context.
- **Reader:** [existing ops API](../../src/nevo/api/media_ops.py) and all current accounting pages/exports.
- **History/gap:** media rows have no event-time route/school dimension; surviving lesson joins can help, but deleted/unattributed rows cannot be assigned safely. Gateway and media records are different accounting surfaces; define overlap before summing. No verified balance/top-up ledger was found. Asset-cache hits and prompt-cache tokens are different metrics.
- **Needed:** event-time attribution without learner identity, shared text/media accounting definitions, active-learner/school denominators, cache eligibility/miss reasons, and audited opening balance/top-ups or provider account integration. Preserve all current deduplication/unknown/currency rules.

### 13. Providers

- **Stored/writer:** media provider attempts via [provider_request](../../src/nevo/ops/media_usage.py); gateway audit aggregates token use, latency, retry count, fallback and error code per gateway request in [service](../../src/nevo/ai_gateway/service.py).
- **Reader:** current image/audio tables and [health diagnostics](../../src/nevo/ops/dashboard/diagnostics.py) already show media failures by provider/operation/status; [in-process provider health](../../src/nevo/ops/provider_health.py) resets on restart.
- **History/gap:** gateway rows summarize logical calls, not every upstream attempt. Media steps include polls/status calls and expected credit-limit failures; raw failure percentages conflate these. Gateway latency and media lifecycle timestamps have different boundaries. Summed retry tokens do not yield a separately attributable retry bill.
- **Needed:** distinguish logical requests, HTTP attempts, generation runs, polls, transport failures, expected limits, safety/compliance retries, fallback and billable charges; persist attempt-level text usage/latency where missing. Define exact additional retry cost only when evidence supports it.

### 14. Obligations

- **Stored/writer:** [scheduled jobs](../../src/nevo/ops/jobs.py), [retention scheduling](../../src/nevo/ops/scheduled_jobs.py), [purge receipts](../../src/nevo/db/models/retention.py), [retention repository](../../src/nevo/retention/repositories.py), consent status/change fields, `ParentDataRequest` and withdraw-link records.
- **Reader:** [assurance API](../../src/nevo/api/assurance.py) already checks retention last finish/status, overdue learners and receipt totals. [Rights API](../../src/nevo/api/parent_rights.py) and retention receipt APIs expose parts of the workflow.
- **History/gap:** scheduled job rows store the latest execution summary, not every run; purge receipts retain per-subject deletion results. Cross-border consent exists, but consent status is not an actual transfer-by-transfer ledger. [Automatic cross-border request](../../src/nevo/consent/cross_border.py) is explicitly disabled in code; do not present it as automatically sent. Technical incident IDs/client-error logs are not a writable compliance incident register.
- **Needed:** actual transfer metadata linked to applicable consent, rights-request acknowledgement/fulfilment evidence and policy clocks, suitable job history, and controlled incident lifecycle/history. Map to existing policy; do not invent legal deadlines in reporting.

### 15. Money

- **Stored/writer:** [billing models](../../src/nevo/db/models/billing.py) contain school invoices, transactions, reversal timestamps and webhook events; [payment service](../../src/nevo/payments/service.py), [repositories](../../src/nevo/payments/repositories.py), issuance jobs and [billing APIs](../../src/nevo/api/billing.py) manage them. There is also a separate `BillingLedger`; establish its relationship to product invoices before aggregating.
- **Stored/writer/reader:** [individual purchases](../../src/nevo/db/models/me.py), [individual billing](../../src/nevo/me/billing.py), and [subscription APIs](../../src/nevo/api/me_billing.py) preserve checkout status, paid periods and `test_mode`.
- **History/gap:** core workflows exist; no unified platform financial report was found. Individual purchase statuses are pending/success/failed/abandoned, not a dedicated refund/reversal lifecycle. School reversal evidence must not be assumed to cover individual purchases. Current mode does not establish historical transaction mode.
- **Needed:** invoice/payment reconciliation, partial/duplicate/unallocated cases where applicable, individual reversal/adjustment policy and evidence, historical test/live separation, currencies and entitled-period reporting. Keep this distinct from provider invoice reconciliation.

### 16. System health

- **Stored/writer/reader:** [health page](../../src/nevo/ops/dashboard/health.py), [shared diagnostics](../../src/nevo/ops/dashboard/diagnostics.py), existing `/health`, [provider health](../../src/nevo/ops/provider_health.py), [scheduled-job records](../../src/nevo/db/models/scheduled_job.py) and daily [system heartbeat](../../src/nevo/db/models/heartbeat.py).
- **Available:** normalized badges/timestamps, attention/next checks, configuration versus observed health, provider reasons, stale evidence, queue age/leases and build/schema/infrastructure context.
- **Limit:** a daily system heartbeat or a last completed generation is not per-worker liveness. Historical endpoint error/latency trends and a common deployment/log timeline are not supplied by the current page. Existing alerts are on-page; external notifications are not set up by this work.
- **Needed:** preserve the baseline; add separately scoped process heartbeats, bounded service-level trends, coverage, and deploy correlation as operational enhancements.

### 17. Navigation

- **Existing clues:** lesson/session exit position, section signals, Ask Nevo `current_page`/context and client-error context. These only cover selected actions.
- **Writer/reader search:** inspected [signal catalogue/vocabulary](../../src/nevo/domain/signal_events/vocabulary.py), signal ingestion, [frontend router](../../frontend/src/App.tsx) and [live API client](../../frontend/src/api/live.ts). No complete screen-open/sequence/entry-source analytics writer or reader was found. Generic navigation-related engagement indicators are not equivalent to page views.
- **Needed:** minimal allowed screen IDs, source/target/entry point, session and route, client event ID, sequence and timestamps, foreground boundaries, and delivery deduplication. Exclude scenario/demo traffic. Confirm actual deployed school/player client ownership before implementing client capture; the frontend here is not proof of coverage of every production client.
- **History:** cannot reconstruct unopened screens, full navigation paths or true dwell time from API requests after the fact. Dead-screen reporting also needs an inventory of eligible/reachable screens and eligible users.

### 18. School results

- **Search:** inspected models, APIs, frontend, and tests for external marks, exam results and term-result entry/import. Found internal lesson assessments, practice attempts, probes and overrides; no separate school assessment result workflow/model/read was found.
- **Needed:** assessment definition and version, school/class/academic period/subject, maximum mark/scale, date, learner or cohort scope, input provenance, validation, authorized entry/import and correction history. Decide whether schools submit per-learner marks or aggregates before choosing the schema.
- **Comparison:** align cohorts, subject/concepts, dates, participation and scales; display external results beside mastery. A mark is not a mastery level and an association is not proof of product effect.
- **History:** real prior school results may be imported with source dates and provenance; Nevo cannot manufacture missing exam history. Individual route is not applicable.

## Existing dashboard preservation baseline

| Capability to preserve | Implementation/read | Baseline evidence |
| --- | --- | --- |
| Eight current pages and shared date navigation | [shell](../../src/nevo/ops/dashboard/shell.py), [pages](../../src/nevo/ops/dashboard/pages.py), [API](../../src/nevo/api/media_ops.py) | Routes/rendering inspected; API tests passed |
| Daily totals, grouped records, comparisons | [report builder](../../src/nevo/ops/media_usage.py) | Existing API comparison/render tests passed |
| Assets versus references; lesson costs including unknown attribution | Same report builder and pages | Code inspected; keep explicit scope/unknowns |
| CSV authentication, no-store behavior and safe cells | Media ops API | Existing CSV/auth tests passed |
| Provider invoice comparison and narration calculator | Media ops API/pages | Existing accounting API tests passed |
| Exact YarnGPT job credits, immutable recorded prices, currencies, charge deduplication | Media ledger/report builder | Code and existing ledger tests inspected; DB-backed ledger suite not run in this phase |
| Health reasons, expected limits, stale evidence, queues, diagnostics | Health page/shared diagnostics | Existing health tests passed |
| Existing JSON schema and routes | Media ops API | Mock-backed API tests passed; no deployed API check claimed |

No existing dashboard feature was removed or rewritten during the inventory.

## Measurement contract for implementation

These are recommended implementation definitions grounded in current behavior. Unresolved product/policy choices are explicit; they are not claimed as already agreed or implemented.

| Metric | Definition/boundary |
| --- | --- |
| Route | Use `User.account_type` and [learner scope](../../src/nevo/intelligence/learner_scope.py) for learner evidence; persist event-time route for new history. Lesson-owned school versus individual attribution for shared preparation costs. Unknown is a separate reconciled bucket. |
| Cohort | School/class membership at the relevant event or report baseline; record the chosen convention. Current enrollments alone must not rewrite prior term cohorts. Reuse enrollment history where complete. |
| Mastery state | Reuse `level_state`: reached requires probability at least 0.7 and at least two independent passes; working requires observed evidence and a pass; not means observed without a pass; absent means no eligible level evidence. Supported/seeded state stays distinguishable. |
| Movement | Count evidenced state/level transitions in the window. Report distinct learner-concept-level movers separately from transition counts, and show regressions. Highest-level movement follows the shared contiguous-level rule. |
| Time to reach | First eligible level evidence to first qualifying reached transition; exclude baseline seed as an observed answer. Show unreached/censored cases and coverage; do not calculate duration only from survivors without labelling it. |
| Intervention outcome | Same learner/concept/target level; preserve offer, uptake and application denominators. Show next eligible check plus later-session outcomes separately. Exact follow-up/session windows need a versioned product definition before a success rate is published. Multiple exposures stay visible. |
| Retention | Independent recall at a defined elapsed delay after qualifying evidence. Initial learning and supported recall are separate. Week/month tolerance bands and overdue/missed grace periods remain to be chosen; pending returns are not failures. |
| Calibration | Existing `/me` prediction against highest correctly answered level in its prediction interval, with unanswered separate. Label this check outcome rather than sustained mastery. School capture remains a dependency. |
| Activation | Individual and school activation are separate funnels. Proposed learner activation is first opened eligible lesson; report first marked check and verified completion as additional stages. Preserve existing school onboarding activation separately. |
| Abandonment/effort | Explicit exited versus inactive/open versus verified completed; active time excludes observed away/busy intervals. Inactivity cutoff remains to be chosen. Missing end events do not prove a learner chose to abandon. |
| Active learner/month | Proposed: distinct non-synthetic learners with a valid lesson session in the calendar month; show marked-check participants separately. Include zero-cost active learners in the denominator. Freeze this definition before unit-cost publication. |
| Unit cost | Define text-model upload preparation boundary; exclude images for the stated $0.20 comparison and show audio/safety/retries separately. Shared school upload preparation is counted once. State billable evidence/estimate coverage and currency. |
| Cache reuse | Asset-type eligible cache hits divided by eligible generation requests, with new content/ineligible cases separate. Prompt-cache token reuse is reported separately. Historical hit/run ratio is only a proxy when eligibility was not recorded. |
| Provider failure | Separate failed logical requests from failed upstream attempts and generation outcomes. Split expected limits, validation/auth/rate-limit/transport and safety/compliance outcomes; show sample size and period. |
| Money | Exclude test purchases from revenue, retain currency, separate billed/paid/reversed/entitled periods, and reconcile authoritative invoice/transaction sources. Test/live evidence must be historical where possible. |
| External marks | Compare only aligned school/cohort/period/subject/scale with participation and provenance. Do not convert internal checks to school exam results. |
| Time/coverage | Store UTC; show timezone and exact half-open period boundaries. Recommended term reporting uses the school's academic configuration and Africa/Lagos where applicable, with a recorded timezone. Show first reliable collection date per source/route/client. |

## Access, privacy, and retention boundaries

- Keep current media ops routes identity-free and protected by the existing ops credential. That shared credential does not provide individual staff attribution for learner drill-downs or writes.
- Reuse established school roles/assignment scoping for school views. Define explicit platform capabilities for aggregate outcomes, identifiable learner investigation, finance, consent/safeguarding, exports, and assessment/incident writes; use named staff authentication and audit access to sensitive detail.
- Reuse the existing reporting floor of five learners with data from [transformation metrics](../../src/nevo/transformation_metrics/service.py) for public/shared cohort figures as a baseline. Small-cell suppression must also cover drill-downs, filters and exports; internal sensitive-detail access is a separate permission, not a way to publish suppressed counts.
- Do not export raw learner questions, answers, private signal payloads or inferred affect/accommodations into a published report. Store only the evidence needed for the defined analysis.
- New evidence tables need purge/retention integration and an explicit decision about lawful de-identified aggregates. Do not retain identifiable evidence indefinitely just to keep a report reproducible.
- Cross-border consent reporting must distinguish consent granted from an actual transfer and its applicable policy/provider evidence. This inventory does not assert legal compliance.

## Historical recovery

| Can recover, subject to source/coverage checks | Cannot recover reliably after the fact |
| --- | --- |
| Recorded attempts, snapshots, outcomes and submission times | Unrecorded screen visits, offers, accepts, exits and active dwell |
| Current mastery and first stored strengthening timestamp | All historical mastery states, regressions, and first evidence from current rows alone |
| Review outcomes and recorded post-review schedule snapshots | Every missed/rescheduled opportunity where no lifecycle history exists |
| Persisted signals, adaptation decisions and profile/accommodation changes | Exact supporting cross-session IDs from summary counts alone |
| Preparation duration from retained upload timing runs | Historical photo read/refusal/skip events for an unimplemented workflow |
| Existing media charges/credit observations and gateway summaries | Exact historical balance, missing usage, separate retry charge, or deleted-lesson route without evidence |
| Payment/invoice/purchased-period records and school reversals | Historical individual reversal facts not recorded by a lifecycle |
| Real school records imported with provenance | School marks inferred from Nevo checks |

Attempt replay may produce a newly computed trajectory, but it is not an observed historical trajectory unless original engine/config/content inputs and ordering are reproducible. Label any such reconstruction with its method/version; never silently present it as original evidence.

## Prioritized instrumentation backlog

“Before term” means evidence must start being captured then, even where the final screen is scheduled for a later phase.

| Priority | Change | Completion evidence |
| --- | --- | --- |
| P0 — environment | Identify current deployment/database, schema revision and route flags; dated provider/cache aggregates | Correct environment attested; unknowns retained; no reliance on stale checkout DB |
| P0 — before term | Mastery before/after transition ledger linked transactionally to source attempt | Individual/school journeys, duplicates, seeds, supported/independent evidence, regressions and missing timing covered |
| P0 — before term | Intervention IDs and offer/take/apply lifecycle with target concept/level | Each supported mechanic has observable exposure and outcome eligibility; unavailable mechanics explicit |
| P0 — before term | Durable accommodation/scaffold/affect evidence links and versions | A slow-layer change can be explained from retained cross-session evidence without recomputing a moving window |
| P0 — before term | Review opportunity history and recall delay | Scheduled/due/taken/missed/pending and independent/supported return distinguishable |
| P0 — before term | Signal deduplication, provenance, timing and navigation contract | Offline/retry/reordered batches do not inflate counts; deployed clients identified and coverage shown |
| P0 — before term | Event-time route/cohort/content version; purge and access integration | Totals reconcile; class moves/deleted records do not invent attribution; authorized detail only |
| P0 — workflow | School assessment entry/import contract and first input path | Validated provenance/scale/term/corrections; available early enough to collect baseline and end-term marks |
| P1 | Unified text/media attempt and cost attribution; cache eligibility | No overlapping accounting; retry cost known only when separately observed; route/unknown reconciliation |
| P1 | Verified credit opening balance/top-up source | Audited balance/reconciliation and honest forecast confidence |
| P1 | Account/hold transitions and operational funnels | Consent delivery failures and oldest waits actionable; activation definitions versioned |
| P1 | Transfer/request/incident lifecycle and financial reconciliation | Policy clocks, named actors, historical payment mode and adjustments available |
| P1 | Service trends and worker heartbeats | Per-process liveness distinguished from activity and daily heartbeat |

## Revised implementation sequence and effort

1. **Environment verification and first telemetry slice:** check the current deployment, then implement mastery transitions with shared provenance/route/cohort conventions. Do not enable school collection flags blindly; their timing/review prerequisites are deliberate.
2. **Finish before-term capture:** intervention lifecycle, slow evidence, review opportunities, deduplicated signals/navigation and school result input. Agree unresolved windows/definitions while implementing these contracts. Coordinate client changes in the actual school/player repositories.
3. **Phase 2 report:** reuse current-state reads and add movement, step rankings, intervention follow-up, retention cohorts and school-result comparison.
4. **Phase 3:** expose affect/scaffold/calibration/reading/engagement trends using the evidence captured earlier. School calibration and camera work are explicit product dependencies, not reporting-only changes.
5. **Phases 4–5:** extend retained ops/accounting tools, then financial/obligation workflows. Bring credit reconciliation or confirmed provider failures forward if current-environment evidence makes them urgent.
6. **Phase 6:** reproducible privacy-safe report, consistent navigation, query performance, staff guidance, CI and authorized deployment verification.

Planning estimate for the full specification: **roughly 6–12 engineering weeks for one engineer**, including backend/reporting/client/workflow work and validation. This is a judgment-based range, not a measured commitment. Missing production verification, client ownership, photo workflow scope, school calibration, assessment input shape and policy decisions can change it substantially. Instrumentation and operational fixes can ship in small slices well before the complete console. A calendar schedule needs the school start/term dates and those dependencies resolved.

## Validation and Phase 0 checkpoint

- Inspected models and concrete writers/readers for all 18 sections; searched the local frontend and backend for navigation and external-results workflows.
- Read-only configured-database counts and schema checks completed; stale/missing data explicitly scoped above. Runtime failure/cache claims and current production flags remain unverified rather than reported as zero or healthy.
- Ran `.venv/bin/pytest -q tests/ops/test_media_ops_api.py tests/ops/test_dashboard_health.py tests/test_mastery_read_states.py tests/test_a_paper_work_photo_is_never_stored.py`: **59 passed**, one existing Starlette/httpx deprecation warning. These are focused baseline checks, not a full suite, CI result, or production acceptance test.
- No schema changes, application code changes, production writes, paid probes, or outbound messages were made.

**Phase 0 code inventory is complete.** The production evidence check and unresolved measurement/product choices remain named dependencies. Start Phase 1 with environment verification plus the mastery-transition slice; do not describe the whole dashboard or current live collection as verified.

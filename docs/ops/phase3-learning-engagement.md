# Phase 3: explain learning and engagement

Date: 24 December 2026.
Status: implemented and validated locally. Not committed or deployed.
Plan: [dashboard expansion](dashboard-expansion-plan.md).

## Implemented surfaces

The ops console gains **Learning and engagement**, beside Learning outcomes and all existing media/health pages. It covers specification sections 4, 5, 7, 8 and 9 with source-backed aggregate reports and explicit evidence gaps.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/ops/media-usage/view/learning-experience` | Server-rendered report with separate subject sections |
| `GET /api/ops/learning-experience` | Aggregate JSON using the same suppression rules |
| `GET /api/ops/learning-experience/report.md` | Downloadable evidence summary |

All formats require the existing platform ops credential, use `no-store`, and contain no learner identities, private question/answer text, or mastery probabilities. The HTML reuses the common shell, dates, typography and tables. The shared filter renderer now accepts the appropriate report path so Phase 2 links remain unchanged.

Date/route/school/class filters follow Phase 2: whole UTC days, maximum 366 days; an individual route cannot select a school cohort. Sources are queried sequentially on one session, with a 20-second combined deadline. Each source is capped; overflow requires narrower filters rather than publishing truncated counts.

## Evidence and definitions

### Affect and response

- Report recorded frustration, confusion and boredom only. Engine decisions and learner reports remain distinct.
- Response counts use the normalized engine action vocabulary; unknown actions become a fixed other bucket, never raw payload text.
- Follow-up is later observed evidence for the same learner/concept in a bounded window. It is temporal association, not a treatment-effect or success-rate claim.
- Boredom's accepted harder work and later recorded activity are visible where observed. A later same-concept fade is a separate observation. The current scaffold log does not establish a session-linked applied withdrawal, so `scaffoldWithdrawal` and `bothObserved` stay unavailable. An offer or accepted option is not silently promoted to proof that both required responses occurred.

### Scaffolds and accommodations

- Show recorded support reductions/increases, subsequent evidence, and unresolved follow-up.
- A later reached check alone is not evidence that mastery held. `previouslyReachedLevelHeldAfterFading` requires a retained reached baseline before fading and a strictly later check on the same observed level. `reachedAtNextObservedCheck` is a separate association.
- The scaffold log lacks a reliable session/target-level link, so the broad `masteryHeldAfterFading` claim remains unavailable. The report does not reconstruct an absent target.
- Accommodation changes show recorded establishment/withdrawal, available multi-lesson summary evidence and lesson counts. Completed durations need both endpoints. The latest retained change supports an explicitly current recorded-active snapshot and duration; it is not proof of current screen delivery.
- Versioned slow-profile history contributes audit-coverage counts. Exact supporting session/event links remain unavailable where the original change did not retain them. Summary counts are not advertised as a complete auditable chain.

### Calibration

- Preserve the existing expected-level versus highest-correctly-answered-check definition. This differs from sustained mastery and its independent-pass threshold.
- Prediction intervals are bounded by the next prediction for that learner/lesson and the observed cutoff. Equal-timestamp predictions are ambiguous rather than arbitrarily ordered.
- No eligible levelled response, unresolved grading, ambiguity, and graded responses are separate. A nullable verdict is pending marking, not evidence of overconfidence. Unknown intervals do not enter gap means or matched comparisons.
- Weekly trends and same-learner comparisons between elapsed window halves are available when privacy/coverage permits. The matched comparison avoids treating a changed population as personal improvement.
- School predictions are not captured by the current product; school calibration is explicitly unavailable rather than inferred from answers.

### Reading separately

- Current reading state reuses the existing shared reading rule and retained text-demand evidence: at demand, likely support needed, low demand and no evidence are distinct.
- Historical reading/concept estimate directions are reported separately from mastery achievement. Seeded/unobserved, invalid, unsupported-version and incompatible-model baselines do not create progress.
- Historical reading-support state changes remain unavailable because the old snapshots do not preserve all demand context required to reproduce that state.
- These estimates are functional learning signals, not personal/clinical diagnoses or proof of the cause of a wrong answer.

### Engagement and effort

- Started sessions, declared completion, server-verified completion, explicit exits, missing ends and open state at the observed cutoff are separate facts. An unclosed session is not active study or confirmed abandonment.
- Session durations are closed-session wall-clock intervals. Return intervals use retained prior session starts; repeat visits are distinct from first visits. They are not active effort.
- Lesson-duration groups and same-lesson server-mapped section groups are published only with adequate participants. Section positions do not imply comparable content across lessons. Small lesson/section partitions are withheld to prevent subtraction from pooled totals.
- Section durations remain recorded client observations. A client-supplied adjustment flag or current global setting does not prove historical verification; verified adjusted/active study time remains unavailable.
- Exact repeated client event IDs or identical retained observation fingerprints are conservatively deduplicated. This is not proof the legacy client stream has complete delivery or stable IDs.
- First-correct timing is the interval from recorded session start to an online server-recorded correct submission with known verification. It is not question-presentation latency. Offline reconciliations, including those arriving after session end, contribute a separate coverage count and never response timing.
- Missing question-presentation boundaries keep first-question latency unavailable. Invalid timestamps, unknown timing units and incomplete joins remain explicit coverage gaps.
- Drop-off displays only bounded structural numeric positions or an unclassified bucket. Current saved progress and historical explicit session exits are not combined into one supposed historical path.

## Cutoffs, cohort boundaries and privacy

- Requested `until` remains separate from `observedUntil`, which is no later than actual report generation. Future term ends cannot establish elapsed follow-up or future zero activity. Entirely future windows are awaiting-period evidence, while expressly current snapshots may still be available.
- Observation cutoffs and current snapshot timestamps appear in HTML and Markdown. All stored boundaries/reporting dates are UTC.
- Non-synthetic students and schools only; purged learners are excluded. Route splits and unknown attribution are preserved. Legacy/current source cohort reads use current membership and say so; they do not invent earlier enrollment history.
- Reuse the five-learner floor. Small nonzero partitions, duration contributors, overlapping response families, weekly/paired cohorts, and complementary cells are withheld consistently across formats. No raw probabilities, authored text, user IDs or names are exported.
- API failure is an availability error, not a zero-filled report. A source row-cap failure returns a request to narrow filters.

## Implementation and validation

The source modules are `ops/affect_scaffold_report.py`, `ops/calibration_reading_report.py` and `ops/engagement_report.py`. The API/page/export are in `api/ops_learning_experience.py` and `ops/dashboard/learning_experience.py`. No new schema or collection flag is required for Phase 3's read-only reporting.

Validation covers source and cohort scope, synthetic exclusion, privacy/complements, observed versus current time, future periods, grading gaps, before/after scaffold baselines, accommodation endpoints, offline reconciliation, source caps, permissions and matching table columns. Real SQL tests use an isolated local PostgreSQL 16 server and UUID-scoped fixtures or disposable databases.

- **668 tests passed** across all ops/intelligence tests and selected learning-runtime, mastery, calibration, harness, school-result, retention, reset and migration suites. After the final changes, all **98 Phase 3 tests** passed again, including real database queries, future-window accommodation handling and API/rendering checks.
- All five new source modules pass targeted strict type checks. The repository mypy gate passes at its existing **1,469-error** baseline; this does not claim the repository is free of type debt.
- Lint and formatting pass across tracked Python and the new Phase 3 files (**1,392 files** checked for formatting). Unrelated untracked audit artifacts were excluded and left untouched.
- The release migration chain was tested on fresh PostgreSQL 16 databases, including downgrade from `0201` to `0200` and upgrade back to the single head. Phase 3 itself adds no migration.
- Existing FastAPI/SQLAlchemy deprecation warnings remain. The isolated temporary database server was removed after final validation; shared local databases were left untouched.

## Remaining dependencies

These reports cannot replace the remaining Phase 1 capture work: durable slow-evidence links, a shared intervention lifecycle, full review opportunities, verified effort boundaries and client delivery/deduplication. They surface those gaps instead of pretending they are zero. School calibration capture, verified school timing and the school-result frontend entry form remain separate product work.

Phase 2 is the deployed `af9d80a`/`0201` release. Phase 3 remains local for review and is not part of that release.

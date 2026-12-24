# Phase 2: learning outcomes and school results

Date: 24 December 2026.
Status: released as `af9d80a`, migration `0201`; CI and direct live verification passed.
Plan: [dashboard expansion](dashboard-expansion-plan.md).

## Release verification

[CI run 51588785753](https://github.com/teslimsadiqnevo/nevo-backend-2.0/actions/runs/51588785753) passed the full test and deployment jobs. Direct checks on 24 December 2026 confirmed Heroku release **v136** succeeded, `/health` returned **af9d80a** with schema **up_to_date**, and the production database revision is **20261224_0201**.

The authenticated outcomes JSON, HTML and Markdown-download routes each returned HTTP 200 with `no-store`. An unauthenticated school assessment request returned 401. The school-result revision audit trigger is present and enabled. All three new assessment/result/history tables were empty at inspection; no synthetic marks or learner-write probes were inserted into production.

Individual per-level collection remains enabled. School collection and verified focus timing remain disabled. These checks establish release readiness, not mature school outcome data or a frontend marks-entry form.

## What is implemented

The existing ops dashboard gains **Learning outcomes**, alongside all eight existing pages. The shared shell now describes the broader operations console. The new view contains:

1. Current knowing/understanding, application and analysis/evaluation states, separated by individual, school and unattributed routes.
2. Selected-period observed mastery changes, regressions, eligible update counts and time-to-reach for fully observed histories.
3. Version-grouped calculation/mini-step rankings with first-attempt versus later correction evidence.
4. The intervention catalogue, observed offers/takes/completions where recorded, and strictly later same-concept evidence associations.
5. Initial learning versus observed spaced returns, independent/supported recall, descriptive week/month delay bins and a separate current due-schedule view.
6. External school assessments, marks and explicitly mapped current mastery comparisons.
7. A Markdown term report and aggregate JSON using the same suppression rules as HTML.

The new reports reuse the existing engine's mastery states and the Phase 1 transition ledger. They do not modify mastery thresholds, enable school collection, create historical evidence, generate media, or move money.

## Ops routes and filters

| Route | Purpose | Access |
| --- | --- | --- |
| `GET /api/ops/media-usage/view/learning-outcomes` | Server-rendered dashboard | Existing ops Basic/key credential |
| `GET /api/ops/learning-outcomes` | Aggregate JSON | Same |
| `GET /api/ops/learning-outcomes/report.md` | Downloadable term report | Same |

Filters: `from`, `until`, `route=all|individual|school`, optional `schoolId` and `classId`. UI date filters use whole UTC days; the JSON states the exclusive upper boundary. Periods are limited to 366 days. An individual route cannot also specify a school cohort.

The ops interface exposes no learner identities, raw answers, private questions, or mastery probabilities. Identifiable assessment entry and results use the separate named-staff API below; the shared ops key grants no school-result write authority.

## Measurement boundaries

| Surface | Interpretation and limits |
| --- | --- |
| Current mastery | Current snapshot, explicitly not the snapshot at a historical selected end date. Population consists of observed learner/concept pairs, not the complete assigned/owned curriculum. Unobserved levels within those pairs remain no-evidence. |
| Movement | Transitions to reached, regressions and state changes observed in version-1 ledger rows. Re-attainment can count again; these are transitions rather than distinct concepts or learners moving up their highest level. Unsupported evidence versions do not count as progress. |
| Time to reach | First eligible observed level evidence through reached, only when the source history is complete enough. Existing baseline histories are censored. Too-fast/no-evidence updates do not start the learning clock. |
| Step rankings | Comparable lesson/segment/question/version groups. Calculation and mini-step evidence only. Missing first attempts in a selected window are not reconstructed; later passes mean later recorded passes within that window. Widespread/subset labels describe an observed pattern, not a verdict about learners or teaching quality. |
| Interventions | Recorded signals, decisions and session snapshots remain distinct units. The catalogue includes re-teach, picture/listen/try/simpler/stepwise/talk, learner controls, engine/learner format changes, harder questions and Ask Nevo. Unknown lifecycle stages stay unknown. |
| Follow-up | Next strictly later collected version-1 level evidence on the same learner/concept/route, within seven days and the report end. Timing alone is association; overlapping exposures and missing stable lifecycle links prevent a defensible intervention success rate. Legacy Ask Nevo without exact concept context has no guessed outcome link. |
| Retention | A return needs prior retained, applied review evidence; initial sessions and missing prior history are separate. Independent recall is distinct from hints/repeated attempts. Delay bins are 6 to under 9 days and 27 to under 34 days since the prior recorded review. They are descriptive bins, not a trial design. |
| Schedule | Current schedules and due/not-yet-due state, explicitly as of report generation. Historical scheduled/due/missed counts remain unavailable without a complete opportunity lifecycle. |
| Cohorts | Current snapshot and legacy session/review sources use current membership. Transition history uses its saved processing-time route/school/class context. The report labels these boundaries; it does not invent missing past membership. |
| External marks | Actual school-supplied results with their own subject, period, date, maximum, scale and provenance. Comparisons use explicit concept mappings and current Nevo mastery, not mastery reconstructed at exam time. Neither correlation nor a subsequent pass proves causation. |

Source reads are capped. Mastery source overflow returns explicit unavailable coverage; intervention/retention overflow asks for narrower filters. External-result reporting is bounded to 200 assessments and 10,000 results per assessment, with explicit unavailable reasons instead of partial success. The combined report has a 20-second deadline. Query failures produce an availability error rather than zeros.

## School assessment workflow

Migration `20261224_0201` adds assessment definitions, current results and immutable result revisions. These are external results, not internal lesson checks or probe scores.

All endpoints below require a named authenticated school staff member with the existing teaching or oversight capability. Teachers and teaching-scope administrators need class assignment; oversight administrators are restricted to their own school. Learners, individuals and shared ops credentials cannot write results.

| Endpoint | Behavior |
| --- | --- |
| `POST /api/v1/school-assessments` | Create an immutable definition using an idempotent client reference |
| `GET /api/v1/school-assessments?classId=...` | Bounded, paginated class definitions |
| `GET /api/v1/school-assessments/{id}` | Read an authorized definition |
| `PUT /api/v1/school-assessments/{id}/results` | Atomic JSON entry/import batch, maximum 500 results |
| `GET /api/v1/school-assessments/{id}/results` | Scoped, paginated results plus explicitly current mastery |
| `GET /api/v1/school-assessments/{id}/history` | Scoped, paginated correction history |

A definition supplies:

```json
{
  "clientAssessmentId": "<unique UUID for this import>",
  "classId": "<authorized class UUID>",
  "title": "First term mathematics assessment",
  "academicPeriod": "2026/2027 term 1",
  "subject": "Mathematics",
  "scale": "marks",
  "maxMark": 100,
  "periodStart": "2027-01-04",
  "periodEnd": "2027-04-02",
  "assessedOn": "2027-03-26",
  "provenance": "School assessment register, approved entry",
  "conceptIds": ["<explicitly mapped school concept UUID>"]
}
```

The UUID placeholders must be replaced with real, authorized references. Scored, absent and missing results are different states; absent/missing carry no mark. An initial batch can omit a correction reason. Changing an existing value requires both its expected revision and a nonempty reason:

```json
{
  "results": [
    {
      "studentId": "<school learner UUID>",
      "status": "scored",
      "mark": 72,
      "expectedRevision": 1
    }
  ],
  "reason": "Corrected transcription against the approved register"
}
```

All rows are validated before a batch is changed. Marks must be finite and within the assessment maximum. Duplicate students, wrong schools, invalid enrollment, stale revisions and conflicting definition references are rejected. Same-value retries are no-ops. PostgreSQL serializes result imports/corrections per assessment; definition creation uses a unique client reference and conflict handling.

New result entries require validated current class enrollment. Existing same-school results establish the prior assessment cohort and remain correctable after a class move. Arbitrary historical roster membership is not inferred; historical first-time imports after learners have moved need an explicit roster-evidence extension.

**Interface limitation:** this is a backend JSON entry/import workflow. A school-console entry form or spreadsheet upload interface is not included here. The API is ready for an authorized frontend integration.

## Privacy, reset, and retention

- Non-synthetic learners and schools only in aggregates. No identities/probabilities/private answer content leave the ops report.
- Reuse the five-learner reporting floor. Small nonzero cells and complementary cells are withheld. Small route groups also suppress complementary totals. Overlapping intervention families, recall partitions, mixed assessment status groups and concept state partitions are conservatively suppressed when necessary.
- Suppressed assessment partitions omit titles, dates, source IDs, totals and mean marks. A mean also requires sufficient scored observations. Unknown/pending data is never converted to zero.
- Named staff reads remain school/class scoped. Definition metadata is stable; every result change has an actor, reason, revision and timestamp. Ordinary mutation of revision history is rejected by a database trigger; the existing due, receipted retention purge may erase learner-linked results/history.
- A progress reset preserves external school marks and their correction history; they are assessment/audit records, not in-product practice progress.
- Publishing a report still requires the review appropriate to its intended audience. Internal assessment reads and a downloadable aggregate report are different permissions and data products.

## Validation and remaining work

The focused reporting/workflow/reset suite passed 72 tests. It includes real PostgreSQL reads and writes, synthetic exclusion, current versus historical scope, no-evidence/zero handling, source caps, microcell/complementary suppression, observed follow-up, out-of-window prior reviews, correction history, idempotent entry, class moves, unauthorized school access and retention purging. A further subsection-label test was added and the final 13-case report/API suite passed.

Broader validation completed on an isolated local PostgreSQL 16 server:

- **530 tests passed** across all ops and intelligence tests, school results, retention/reset/migration checks, and selected individual learning/mastery/calibration/harness integration suites.
- Initial fresh-database checks used the draft `0199` revision and its parent `0198`. The release revision is `0201`, following upstream `0200`, so it remains a single migration chain; this chain is checked again before release.
- All tracked Python and the new Phase 2 files passed lint and formatting (1,381 files checked for formatting). Existing untracked audit-output scripts were excluded and left untouched.
- The eight new source modules passed targeted strict type checks. The repository's mypy gate remains at 1,470 existing errors; this is not a claim of a type-error-free repository.
- Existing dependency deprecation warnings remain. Temporary test databases/server were removed after validation; the shared test schema changed by another local checkout was not downgraded or stamped.

The earlier verified Phase 1 release is documented in [the release notes](mastery-transition-evidence.md). Phase 3 reporting is a separate local change described in [its implementation notes](phase3-learning-engagement.md).

The remaining Phase 1 intervention lifecycle, review-opportunity, navigation/deduplication and slow-evidence work still matters. The reporting surfaces are ready to consume better evidence; they cannot reconstruct actions never recorded. School per-level collection remains disabled pending its existing prerequisites. A complete grant evaluation still needs mature term data, school baseline/end-term results, defined cohorts/windows and a defensible evaluation design.

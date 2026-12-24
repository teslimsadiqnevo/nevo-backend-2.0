# Phase 1: deployment verification and mastery-transition evidence

Date: 23 December 2026.
Scope: first implementation slice of [Phase 1](dashboard-expansion-plan.md). Other Phase 1 instrumentation remains pending.

## Release verified — 24 December 2026

Committed and pushed as `6e2abb9`, followed by reset-classification fix `10a2d6e`. The first CI run correctly blocked deployment because the reset registry had not classified the new ledger. The fix preserves it as append-only audit history and adds a regression guard.

[CI run 51580233926](https://github.com/teslimsadiqnevo/nevo-backend-2.0/actions/runs/51580233926) passed the full test job, downgrade check, deployment and smoke check. Direct verification confirmed:

- Heroku release **v134**, succeeded, deploying `10a2d6ef`.
- Canonical `/health`: HTTP 200, commit **10a2d6e**, schema **up_to_date**.
- Production database revision **20261223_0198**.
- `mastery_evidence_immutable` trigger present and enabled.
- Authenticated system-health page: HTTP 200 with `no-store`.
- Individual collection remains enabled; school collection and verified focus timing remain disabled.

The ledger had zero rows at inspection. Deployment/schema readiness is verified; end-to-end capture through new normal learner activity has not yet been observed. No learner-write probe or paid generation was performed. The implementation-time notes below describe the pre-release checks, not an assertion that the code is still undeployed.

## Verified deployment

The canonical `https://api.nevolearning.com/health` returned HTTP 200, commit `5f480a0`, and schema `up_to_date`. The deployment workflow targets Heroku app `nevo-backend-eu`; Heroku reported web release v133 running. Read its configuration directly, without printing credentials, and used that app's configured database for aggregate checks inside a read-only transaction.

| Production setting/evidence | Observed value |
| --- | --- |
| App environment | production |
| Database Alembic revision | `20261223_0197` |
| `LEVEL_MASTERY_COLLECTION_ME` | true |
| `LEVEL_MASTERY_COLLECTION_ENABLED` | false |
| `FOCUS_TIMING_VERIFIED` | false |
| `LEVEL_AWARE_RETURN_ENABLED` | false |
| Effective individual per-level collection | enabled |
| Effective school per-level collection | disabled |
| `PAYSTACK_MODE` | test |
| Per-level mastery records | 43: 33 individual/non-synthetic, 10 individual/synthetic |
| Question-attempt table | 579 rows; latest submission 21 December 2026 |
| Decision traces | 113 rows; latest 21 December 2026 |
| Review evidence | 94 rows; latest 11 December 2026 |
| Upload timing records | 13 rows; latest 21 December 2026 |

Counts describe retained records, not distinct learners or demonstrated learning outcomes. Except where split explicitly, they include any synthetic/test records. These checks establish configured eligibility and the existence of evidence, not the completeness of every client journey.

The live app's database differs from the checkout's `.env` database inspected in Phase 0. That explains the earlier missing tables and stale observations. This supersedes the inventory's deployment-verification limitation for these specific checks; it does not verify the quoted provider-failure/cache percentages.

No production data, settings, flags, releases, or provider accounts were changed. School collection remains gated by its existing timing/review prerequisites.

## New ledger

Migration `20261223_0198` adds `mastery_transition_evidence`. The existing marked-attempt transaction records one row for each attempt that reaches a concept mastery update, including updates that leave the numeric state unchanged. Unmarked/unreachable attempts and repeat successful answers that the existing engine ignores do not produce a new update row.

The row contains:

- The source attempt, question, lesson, session, segment and concept references.
- Individual/school route, school, synthetic status, and a snapshot of current class enrollment IDs. `cohortBasis=enrollment_at_processing` makes the boundary explicit; this is not a reconstructed assignment or historic enrollment at an earlier offline event.
- Source submission time and database recording time. Submission time is the stored server submission timestamp; it must not be described as the original device action time for offline work.
- Overall concept/reading mastery before and after, practice counts, model version, seed source, failure attribution, and the model parameters/attention weights used. A seed prior remains distinct from observed progress through `started_from_seed` and the saved counts.
- Target mastery level, its before/after probability, pass/practice counts, shared-reader state, and strengthening timestamp when eligible.
- Explicit level status: collected, collection disabled, unsupported source, unlevelled, unreviewed, missing timing, or unapproved. An ineligible update does not invent a no-evidence level transition; its level snapshots are absent and the reason is retained.
- Correctness, attempt number, effective support/hints, response/minimum time, offline marking and server-verification metadata. Raw answers, prompts, and signal payloads are not copied.
- Evidence/rule versions, a digest of the question snapshot, marking-key version and the collection settings/thresholds used.

Every eligible per-level state uses the existing shared `level_state` rule. The engine's thresholds, approved-question requirements, supported-pass behavior and timing gates are unchanged. `apply_level_mastery` remains a boolean-returning compatibility entry point for historical replays; replaying old answers does not create observed ledger rows.

## Consistency and retention

- The evidence insert shares the answer/mastery transaction. An evidence failure rolls back the attempted update; the ledger cannot silently claim a different state from the committed engine state.
- A unique source-attempt constraint plus checks for committed and pending evidence prevent repeated application from counting the same observed update twice. Existing client-attempt idempotency remains in place.
- The table is internal and is not added to learner, parent, teacher, or school API responses. New staff investigation/export endpoints will need the permissions defined in the inventory.
- Database triggers prevent updates and ordinary deletes. Deletion is permitted only through the existing due, receipted learner-retention purge, or for a row recorded as synthetic, so a seeded test learner can be reset (migration `0200`, 24 Dec). A row's synthetic flag cannot be changed after it is written. The learner ownership FK makes it discoverable by that purge.
- Historical lesson/session/attempt/concept/class references deliberately do not have cascading foreign keys. Removing content or moving class does not remove or rewrite observed evidence. References may become unresolved; future reporting must label that rather than invent content or attribution.
- A historical state existing before rollout is saved as the first captured baseline when next updated. The first ledger row is not necessarily the learner's first-ever evidence. No historical states are backfilled by this migration.

## Rollout and operating checks

1. Apply the additive migration before running the updated application, using the existing release migration process. It creates an empty table and no backfill or paid work.
2. Preserve the verified collection flags. School enablement is a separate rollout after its prerequisites are satisfied.
3. After an authorized release, verify the live build and migration revision. Use ordinary authorized product activity to check new records; do not create learner data or paid generation solely as an unannounced probe.
4. Check new rows by route, level status, timestamps and synthetic status; compare source attempts with updates under the documented exclusions. Rows marked `collection_disabled` are expected for school updates while its flag remains off.
5. Confirm client retries produce no additional source-attempt rows and that the answer path has no new latency/error regression. The new work is database-only, but adds an evidence lookup and a school-enrollment lookup for school updates.

At initial implementation, capture was local and required migration `0198` before release. That release has now been verified above; subsequent qualifying production answers can write the ledger.

Rollback: reverting application code leaves the additive ledger intact. Dropping the migration discards captured evidence and is a destructive data decision; an application rollback is preferable. Current mastery is not rewound by either operation.

## Validation

- New evidence suite: **13 passed**, using the explicitly disposable local runtime database. Includes individual/school capture, disabled collection, missing/too-fast timing, supported passes, regression, committed/pending retry deduplication, atomic rollback, retained cohort after content deletion, immutable records, retention purge and historical replay separation.
- Broader learning/retention/dashboard/state/migration checks: **276 passed**, including the first 12 evidence tests. An additional legacy-replay case was then added and the complete 13-case evidence suite passed.
- Individual learning, mastery, engine, post-lesson, harness, school mastery-read and calibration integration checks: **155 passed** against disposable local databases.
- Fresh disposable database: full upgrade to head, downgrade of the new revision, and upgrade to head all passed. The temporary migration database was removed afterwards.
- Lint and format checks passed for all tracked Python files plus the new implementation/tests/migration. Whole-folder checks also encounter existing untracked security-audit output scripts with lint/format failures; those unrelated files were left untouched.
- The two new source modules type-check cleanly. The repository's ratcheted mypy gate passes at **1,470 existing errors**, down from 1,484 with the original runtime. An explicit missing-concept guard supplies type narrowing; the baseline was lowered as required by the gate. This is not a claim that the whole codebase is type-error-free.
- Existing dependency deprecation warnings remain. No production migration, commit/push, deployment, or live learner-write probe was performed.

## Next Phase 1 slice

Add consistent intervention IDs and offer/take/apply evidence linked to these mastery updates. Then preserve slow-layer supporting references, review opportunities and client-event deduplication/navigation. School results input and the remaining metric-window decisions remain explicit dependencies in the inventory.

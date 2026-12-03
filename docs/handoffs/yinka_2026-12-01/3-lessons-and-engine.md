# Lesson, check and engine asks (FRONTEND_ASKS 2026-12-01): note for Yinka

Everything below is on main: the second batch is commits 5666751 (S52) to ed1a257 (S63 + mypy baseline), and it deploys once CI is green. Each ask is one commit. All field names are camelCase on the wire.

## Lesson and check reads

- **S43**: an upload held by safety at the source now has its own code, `safety_held_at_source`. Before, it shared `safety_held` with a later hold. `safety_held` still means a hold later in the pipeline. The teacher sentence for that later hold says the file was not the problem.
- **S37**: `CohortMasteryRead.learnerCount` and `reportingFloor` are left out of the response when the read is suppressed. When they are present, they are real numbers.
- **S38**: `POST` typed paper-work evidence now answers `countsAsCheckPass: bool`. When it is true, the typed work counts as the check pass. It is written as a checkpoint attempt and goes through the same mastery path. The route now applies the comprehension gate.
- **S23**: new route `GET /api/v1/students/{studentId}/sessions/{sessionId}/attempts` returns `StaffSessionAttemptsRead {studentId, sessionId, lessonId, attempts[]}`.
  - Each attempt carries: `id, questionId, segmentId, source, attemptNumber, question, answerKey, answer, nevoCorrect, correct, verificationStatus, submittedAt, latestOverride`.
  - Errors: 403 `teacher_required`, 404 `session_not_found`.
- **S22**: each row of the class students read has `observationWindowDays` (30). 403 `class_students_forbidden` is now documented in the schema.
- **S25**: `GET /api/v1/students/{id}/profile` gains `completedLessonCount`, the number of distinct lessons with a verified finish.
- **S49**: the record-review response gains `level`: the lowest mastery level among the checks the child answered on that concept in that sitting, using the public level names.
- **S48**: the lesson session response gains `resumePoint {segmentId, partNumber, partCount, partTitle, label ("Part N of M: Title"), stoppedAtUnpassedCheck, unpassedCheckQuestionId}`. `POST /lessons/{id}/session?startAgain=true` closes the open sitting and starts again from the beginning.
- **S51**: new route `GET /api/v1/students/me/due-concepts` returns `{concepts: [{conceptId, conceptName, subject, dueAt, lessonId, segmentId, segmentPosition}]}`. It lists every due concept, using the same eligibility rule as next-work.
- **S52**: when every assignment of a lesson to the child is cancelled, the lesson routes answer **410** `{code: "lesson_withdrawn", reason, message}`, not a bare 404.
  - The routes are open session, progress save and attempts.
  - `reason` is the teacher's cancellation reason. `message` is for the child.
  - The signal batch keeps its events and now also returns `lessonWithdrawn` and `lessonWithdrawnReason`.
- **S40**: a transfer set can be approved as one (C25).
  - `PUT /api/v1/lessons/{id}/transfer-items/{conceptId}/approval` approves all four parts at once.
    - Errors: 404 `transfer_set_not_found`; 409 `transfer_set_incomplete` (the set does not have all four parts).
  - `POST /api/v1/lessons/{id}/transfer-items/{conceptId}/{kind}/replace` regenerates one part. `kind` is `application_a`, `application_b`, `comparison` or `judgement`.
    - The new part is re-checked against the other three. If it doesn't pair, the response is 502 `transfer_pairing_invalid` and nothing changes.
    - Otherwise the new part is reopened and the other three keep their approval.
  - Both routes return `TransferSetResponse {lessonId, conceptId, approved, items: [{questionId, kind, approved}], review}`.
  - Each item's approval is tied to its exact content, so editing one part lapses only that part's approval.
- **S1**: `GET /api/v1/lessons/{id}/class-progress?classId=` gains:
  - `finishedStudentCount`: children with a verified finished sitting.
  - `openedAt`: the earliest open assignment's `availableFrom`, else `assignedAt`. Null if nobody in the class has the lesson.
- **S63**:
  - Part 1: new route `GET /api/v1/classes/{classId}/practicals` returns `{classId, practicals: [{lessonId, lessonTitle, segmentId, segmentTitle, suitable, materials, requirements, safety, approvedBy, approvedAt}]}`.
    - It covers every recorded decision, suitable or not, on the lessons the class has open: lessons assigned to the class or to a child in it, and not cancelled.
    - Teachers and admins only: 403 for a child, 404 for a class that isn't the teacher's.
  - Part 2: a practical is saved **on the lesson section**, not on a class. It is still written by `PUT /lessons/{id}/segments/{segmentId}/class-practical`, so one decision covers every class given that lesson.
  - Part 3 (the 422 `class_practical_details_required`) is not done. It waits on Lydia's L121.
- **S28**: the signal catalogue (`GET /api/v1/signals/catalogue`) now lists `stop_for_day` in every breakType set. The route already accepted it. The catalogue now builds its list from the same enum, so the two can't drift again.

## Engine asks

I couldn't find the text of Lydia's L112, L113 or L103 rulings in the repo or the shared notes. For each ask below I chose a rule and kept it in one place in the code. Tell me if any of them is wrong.

- **S60 (L113)**: `GET /api/v1/classes/{classId}/mastery` gains `concepts[]`, the same shape as a pupil's per-concept read. The read still has no numbers.
  - A level is **reached** when more than half of the pupils observed at it reached it.
  - It is **not** when more than half did not reach it.
  - Otherwise it is **working**.
  - Reading support is **support** when at least half need support, and **none** when more than half met the concept only in light-reading material. Otherwise it is **at**.
  - The rule is in `nevo.mastery.read`.
- **S46 (L112 f)**: new route `POST /api/v1/lessons/{id}/sessions/{sessionId}/step-up {segmentId}` returns `{sessionId, available, segmentId, level, question}`.
  - The item the engine picks:
    - an approved check on the same concept;
    - one level above the child's highest level reached (above knowledge if nothing is reached yet);
    - from this part or an earlier one;
    - not yet passed in this sitting.
  - `available: false` means there is nothing harder to give.
  - Post the answer to the ordinary attempts route. It is marked like any check, with hints on a miss, and the one-question-at-a-time rule lets it through.
  - `question` follows the same answer-key rule as the lesson read: answer keys still ship while STRIP_STUDENT_ANSWERS is off.
- **S47**: `numerals[]` on each segment `body`, check `prompt` and calculation-step `prompt`, in the online read and in the offline package. Each entry is `{value, text, start, end, quantifiable}`.
  - `quantifiable` is true for a whole number from 1 to 20, which is small enough to draw as a quantity before the numeral.
  - Numbers inside words (H2O, CO2) are not counted.
- **S50**: `CalculationStep.layout` is one of `table | vertical | equation | grid | formula`.
  - When the parser gives a valid layout, it is kept. Otherwise each step's layout is derived:
    - an array scaffold → `grid`;
    - a place_value scaffold → `table`;
    - letters with "=" → `formula`;
    - + or − with a number of two or more digits → `vertical`;
    - anything else → `equation`.
  - **Not done:** the parse prompt (`content_parse.default`) doesn't ask the model for a layout yet. That prompt lives in the database and is changed only by migration. Until it is, every layout is derived.
- **S35**: `mechanism` on every lesson segment, online and offline: `co_construction` for a worked calculation, `interactive` for an activity, `explanation` otherwise. The engine already made this choice when it prepared the lesson; this field sends it to the player.

## Not done, and why

- **S63 part 3:** waits on L121.
- **S50 parse prompt:** done 3 Dec (migration 0171). The prompt asks for each step's layout; lessons prepared from then on carry the model's choice, and a step without one is still derived.

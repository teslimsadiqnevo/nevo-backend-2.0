# Next batch

Work promised with a date, in the order it is due. Move a row to **Done**
with its commit when it ships.

| Ask | What | Due | Notes |
|-----|------|-----|-------|
| Lessons open in the format that works | `nevo.intelligence.format_memory`: start from onboarding (audio after `read_aloud` used, else reading), then move the default to a format whose results beat the starting one, and back the same way. Results are first-try check answers, with a section opened and quit counted as a miss in its format; hints are left out. Starting numbers: 8 pieces of evidence in each format, 15 points better, latest 30 per format, moved without a deploy at `PUT /api/ops/format-thresholds`. Recorded per lesson as `openingFormatRead`. | Live | Lydia, 21 and 23 Dec. Sections only open on Listen where they have a recording (ME-K33). |
| Practice for every section | `nevo.content_parsing.practice`: up to one execution and one scenario item per section, written after the lesson is ready and kept only if a second model call reaches the same answer blind. Routes in `nevo.api.practice`. | Live on the server, waiting for screens | Lydia's breakdown, 23 Dec. In a school items wait for a teacher (`/practice/review`, `/practice/approve`). Not done: labelling a diagram (pictures do not record where parts are). Older lessons: `scripts/backfill_practice.py`. A lesson's own activities are not offered as Practice (Lydia, 24 Dec); they are still sent as `interactiveVariant`, and their words stay in the section text. |

## Done

| Ask | Commit | Date |
|-----|--------|------|
| readAloud required on every reading run (422 `read_aloud_required`), after the frontend began sending it (check 92) | the commit adding this row | 23 Dec 2026 |
| ME-K38: the engine's six routes open to /me | a11e8bd | 18 Dec 2026 |

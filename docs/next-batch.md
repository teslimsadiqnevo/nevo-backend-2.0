# Next batch

Work promised with a date, in the order it is due. Move a row to **Done**
with its commit when it ships.

| Ask | What | Due | Notes |
|-----|------|-----|-------|
| Lessons open in the format that works | `nevo.intelligence.format_memory`: start from onboarding (audio after `read_aloud` used, else reading), then move the default to a format whose results beat the starting one, and back the same way. Results are first-try check answers, with a section opened and quit counted as a miss in its format; hints are left out. Starting numbers: 8 pieces of evidence in each format, 15 points better, latest 30 per format, moved without a deploy at `PUT /api/ops/format-thresholds`. Recorded per lesson as `openingFormatRead`. | Live | Lydia, 21 and 23 Dec. Sections only open on Listen where they have a recording (ME-K33). |
| Practice for every section | `nevo.content_parsing.practice`: up to one execution and one scenario item per section, written after the lesson is ready and kept only if a second model call reaches the same answer blind. Routes in `nevo.api.practice`. | Live on the server, waiting for screens | Lydia's breakdown, 23 Dec. In a school items wait for a teacher (`/practice/review`, `/practice/approve`). Not done: labelling a diagram (pictures do not record where parts are). Older lessons: `scripts/backfill_practice.py`. A lesson's own activities are not offered as Practice (Lydia, 24 Dec); they are still sent as `interactiveVariant`, and their words stay in the section text. |
| S187: the waitlist's opening-day email | Built with Lydia's words. On the day: `python -m nevo.me.waitlist_opening` counts, `--send` sends, once to each waitlist address. | The date Lydia gives | Nothing has been sent. Waiting on questions-for-lydia 24 and 25. |
| The provider list for its own page | Every provider and where it operates, sent to Lydia in that shape. The source is `nevo.compliance.subprocessors`; it stays `draft` until OpenAI's project setting is read, then becomes `confirmed`. | Once OpenAI is confirmed | Lydia, 26 Dec. Papertrail is confirmed: United States. |

## Done

| Ask | Commit | Date |
|-----|--------|------|
| The school admin provider list corrected, Papertrail added; the blocked photo has Lydia's own words | the commit adding this row | 26 Dec 2026 |
| T5: a photo the safety check stops comes back as `type_instead`, so the child is offered typing and never a retake | the commit adding this row | 26 Dec 2026 |
| S186: a school is told when its bank transfer is confirmed, in setup or after. Only card payments said so | the commit adding this row | 24 Dec 2026 |
| S180: the first read of a lesson says which format it opens in, before a session exists | the commit adding this row | 24 Dec 2026 |
| T5: the paper-work photo route is on the server; a read stops at 25 seconds and a reader failure is a 503. App screens stay off until Lydia words them | the commit adding this row | 24 Dec 2026 |
| readAloud required on every reading run (422 `read_aloud_required`), after the frontend began sending it (check 92) | the commit adding this row | 23 Dec 2026 |
| ME-K38: the engine's six routes open to /me | a11e8bd | 18 Dec 2026 |

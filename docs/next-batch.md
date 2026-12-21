# Next batch

Work promised with a date, in the order it is due. Move a row to **Done**
with its commit when it ships.

| Ask | What | Due | Notes |
|-----|------|-----|-------|
| First lesson opens on Listen | Built 21 Dec: a learner whose `read_aloud` state is `used` has their first lesson open on audio wherever the section has a recording (`openingFormat` in the delivery state). | Live | Lydia, 21 Dec. Sections only have recordings once narration is back on (ME-K33). |
| Format memory | A new lesson opens in the format the learner spent most of 3 of their last 5 finished lessons in (`nevo.intelligence.format_memory`); otherwise the first-lesson Listen rule | Live | Lydia, 21 Dec. Between the first lesson and a pattern, lessons open as they always did. |
| readAloud required | `POST /api/baseline/trials` refuses a reading run with no `readAloud` (422 `read_aloud_required`) | On branch `read-aloud-required`, waiting for Yinka to send the field | Lydia, 21 Dec. Pushing it first would stop onboarding for every learner from Primary 4 up. |

## Done

| Ask | Commit | Date |
|-----|--------|------|
| ME-K38: the engine's six routes open to /me | a11e8bd | 18 Dec 2026 |

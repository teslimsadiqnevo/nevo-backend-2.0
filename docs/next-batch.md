# Next batch

Work promised with a date, in the order it is due. Move a row to **Done**
with its commit when it ships.

| Ask | What | Due | Notes |
|-----|------|-----|-------|
| Lessons open in the format that works | `nevo.intelligence.format_memory`: start from onboarding (audio after `read_aloud` used, else reading), then move the default to a format whose results beat the starting one, and back the same way. Results are first-try check answers, with a section opened and quit counted as a miss in its format; hints are left out. Starting numbers: 8 pieces of evidence in each format, 15 points better, latest 30 per format, moved without a deploy at `PUT /api/ops/format-thresholds`. Recorded per lesson as `openingFormatRead`. | Live | Lydia, 21 and 23 Dec. Sections only open on Listen where they have a recording (ME-K33). |
| Practice for every section | `nevo.content_parsing.practice`: up to one execution and one scenario item per section, written after the lesson is ready and kept only if a second model call reaches the same answer blind. Routes in `nevo.api.practice`. | Live on the server, waiting for screens | Lydia's breakdown, 23 Dec. In a school items wait for a teacher (`/practice/review`, `/practice/approve`). Not done: labelling a diagram (pictures do not record where parts are). Older lessons: `scripts/backfill_practice.py`. A lesson's own activities are not offered as Practice (Lydia, 24 Dec); they are still sent as `interactiveVariant`, and their words stay in the section text. |
| S187: the waitlist's opening-day email | Send by hand on nevo-backend-eu, once Lydia says so and the product is confirmed up: `python -m nevo.me.waitlist_opening` counts, `--send` sends. Nothing sends it by itself. Before sending, give Lydia the final count and who is left out for having an account, and wait for a yes. | Planned Mon 4 Jan 2027, 18:00 Lagos | Resend was on its free plan on 26 Dec: 100 emails a day, sign-up codes included. Upgrade before the day. |
| A guardian told when their child on /me seems worried, and a child who may be harmed shown who to call | Built on the branch `guardian-safeguarding`. Before it goes live: Teslim rings 627, 07030000203 and 0800 0333 333 and Lydia hears what answers; question 36 is answered, and how an entry reaches the reviewer is built. Its migration 0208 and `single-parent-permission`'s 0207 both follow 0206, so whichever merges second is pointed at the other. An entry from before it goes live is reviewed, never emailed. | After the calls and question 36 | Lydia, 28 Dec. |
| Paystack to live | The checkout and one renewal passed in Paystack's test mode on 29 Dec, run locally. The live site has not taken a test payment yet. The switch is Teslim's word. | Before opening day | Lydia, 28 Dec; Yinka, 28 and 30 Dec. |
| Children held by the one permission | 5 at real schools gave the first half only (Brightwater Academy 4, Lydia's College 1). Their schools send the request again. | When each school next uses Nevo | Counted 29 Dec. |
| The live database's memory | It is on Render's 256 MB plan and was killed for memory on 29 Dec, which failed sign-ins (S210). The app now copes with a restart; the plan is Teslim's to change. | Before 4 Jan | S210. |
| A school's renewal | See the answer to question 30. | After January | Lydia, 28 Dec. |

## Done

| Ask | Commit | Date |
|-----|--------|------|
| After a first wrong answer Nevo offers the section in another format, with nothing held; an answer stays with the format it was given in (question 45 is what the retry counts for) | the commit adding this row | 31 Dec 2026 |
| S212: no day is named while a refused /me renewal is still being tried, and the seven-day email names the day the card is charged. S216 (2): `GET /me/consent` lists `ask_nevo` as blocked too. S207: each legal document holds its own versions, all still 1.0 | 9e63ed8 and the commit adding this row | 30 Dec 2026 |
| S213: each time a safeguarding entry is handed to somebody at a school, who and when is kept in `safety_event_openings` (list, seen or profile). It starts with this deploy; openings before it were never kept. S214: the two shares behind the gap. S215 (2): the check's sentence is no longer kept about what a learner typed | the commit adding this row | 30 Dec 2026 |
| One parent permission (L241); S200 to S205, S210, S211: dead connections replaced and a restart waited out, agreements kept, a refused card keeps its plan until the last try, an unanswered consent link can be sent again, a class counted apart from a child on its first morning | the commit adding this row | 29 Dec 2026 |
| Lydia's three /me renewal emails; with nobody in Learning Support the founding admin is told; an adult on /me being told is recorded | the commit adding this row | 28 Dec 2026 |
| A parent can give back a permission they withdrew, until the child's records are deleted. Every restore had been refused since 1 December | the commit adding this row | 28 Dec 2026 |
| /me months renew by card until cancelled, VAT on top, an invoice for students added partway, and the record that Learning Support was told | the commit adding this row | 28 Dec 2026 |
| The provider page's link in the cross-border email | the commit adding this row | 27 Dec 2026 |
| S94, S97: the school's reports and their exports, outcomes by period, week and year group; who receives each invoice, the founding admin by default, and the PO and tax ID | the commit adding this row | 27 Dec 2026 |
| Yinka's December asks: S162 to S164, S166 to S170, S172 to S175, S179, S180, S182, S185, S191 to S194 (1, 2), S197 | 1fa8cea | 27 Dec 2026 |
| The opening email is sent by a person, not a job; deletion receipts are deleted after 24 months | the commit adding this row | 26 Dec 2026 |
| The provider list is confirmed and public; Lydia's words in the cross-border email; the opening email is dated and skips account holders | the commit adding this row | 26 Dec 2026 |
| The school admin provider list corrected, Papertrail added; the blocked photo has Lydia's own words | the commit adding this row | 26 Dec 2026 |
| T5: a photo the safety check stops comes back as `type_instead`, so the child is offered typing and never a retake | the commit adding this row | 26 Dec 2026 |
| S186: a school is told when its bank transfer is confirmed, in setup or after. Only card payments said so | the commit adding this row | 24 Dec 2026 |
| S180: the first read of a lesson says which format it opens in, before a session exists | the commit adding this row | 24 Dec 2026 |
| T5: the paper-work photo route is on the server; a read stops at 25 seconds and a reader failure is a 503. App screens stay off until Lydia words them | the commit adding this row | 24 Dec 2026 |
| readAloud required on every reading run (422 `read_aloud_required`), after the frontend began sending it (check 92) | the commit adding this row | 23 Dec 2026 |
| ME-K38: the engine's six routes open to /me | a11e8bd | 18 Dec 2026 |
| S220: a calculation whose overall answer the AI left out keeps its steps. The last step's typed number is used, or the AI is asked once more; before, all its steps were dropped and it showed as text. Lessons already made need writing again | the commit adding this row | 31 Dec 2026 |
| S220: a step answered in standard form (3.01 × 10²³) is asked for in two parts a learner can type, the number in front and the power of ten; the overall answer is stored as 3.01 × 10²³, never 3.01e+23. New lessons only | the commit adding this row | 31 Dec 2026 |
| Lesson repairs: each upload is checked as it finishes, and every lesson each 12 hours, for calculations that lost their steps and text kept straight from the file. On /me the repair is applied; in a school the teacher approves it (`GET /api/v1/lessons/{id}/repairs`, `POST .../repairs/{repairId}/approve`, `dismiss` or `undo`). Tried once; the old version is kept; the ops page Lesson repairs lists every one. Audio and pictures are left until they are back on | the commit adding this row | 31 Dec 2026 |
| A repaired calculation's question is answered again without its steps, and the two must match; a question with no single answer stays as text and is listed for a person. Repairs only, not new uploads | the commit adding this row | 1 Jan 2027 |
| S222: recommendedFormat stays on a section while its format offer stands, on "retain" too | the commit adding this row | 1 Jan 2027 |
| S221: each key term carries places, where it stands in the body beside it (start and end, as JavaScript counts) | the commit adding this row | 1 Jan 2027 |
| The repair worker fills in missing parts every 12 hours: simpler and longer versions, hints and Practice, and lost audio and pictures (one test item first; 400 clips and 250 pictures at most a run). In a school they wait for the teacher, and signed-off versions and checks are left alone | the commit adding this row | 2 Jan 2027 |

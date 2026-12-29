# Next batch

Work promised with a date, in the order it is due. Move a row to **Done**
with its commit when it ships.

| Ask | What | Due | Notes |
|-----|------|-----|-------|
| Lessons open in the format that works | `nevo.intelligence.format_memory`: start from onboarding (audio after `read_aloud` used, else reading), then move the default to a format whose results beat the starting one, and back the same way. Results are first-try check answers, with a section opened and quit counted as a miss in its format; hints are left out. Starting numbers: 8 pieces of evidence in each format, 15 points better, latest 30 per format, moved without a deploy at `PUT /api/ops/format-thresholds`. Recorded per lesson as `openingFormatRead`. | Live | Lydia, 21 and 23 Dec. Sections only open on Listen where they have a recording (ME-K33). |
| Practice for every section | `nevo.content_parsing.practice`: up to one execution and one scenario item per section, written after the lesson is ready and kept only if a second model call reaches the same answer blind. Routes in `nevo.api.practice`. | Live on the server, waiting for screens | Lydia's breakdown, 23 Dec. In a school items wait for a teacher (`/practice/review`, `/practice/approve`). Not done: labelling a diagram (pictures do not record where parts are). Older lessons: `scripts/backfill_practice.py`. A lesson's own activities are not offered as Practice (Lydia, 24 Dec); they are still sent as `interactiveVariant`, and their words stay in the section text. |
| S187: the waitlist's opening-day email | Send by hand on nevo-backend-eu, once Lydia says so and the product is confirmed up: `python -m nevo.me.waitlist_opening` counts, `--send` sends. Nothing sends it by itself. Before sending, give Lydia the final count and who is left out for having an account, and wait for a yes. | Planned Mon 4 Jan 2027, 18:00 Lagos | Resend was on its free plan on 26 Dec: 100 emails a day, sign-up codes included. Upgrade before the day. |
| One parent permission (L241) | A parent gives data processing and handling outside Nigeria together, or neither, and the child is held until they do. Built on the branch `single-parent-permission`. | With Yinka's parent page, which must ask both and say what a no means before it can go live | Lydia, 28 Dec. |
| A child who may be at risk: who is told, what they see, and the review | Built on the branch `guardian-safeguarding`, held. See "Before the safeguarding branch goes live" below. | Before under-18s use Ask Nevo on /me in numbers | Lydia, 28 and 29 Dec. |
| Paystack to live | Not before the /me checkout shows the price, the VAT, the total and that the month renews until cancelled, and the plan page can cancel it. | Before opening day | Lydia, 28 Dec. |
| A school's renewal | See the answer to question 30. | After January | Lydia, 28 Dec. |
| S199: consents given on the older words | A yes to handling outside Nigeria is stored as `1.0` since v153 (27 Dec 2026, 09:22 UTC). The school parent page has shown the new words since 27 Dec, and no yes was stored as `1.0` before it did. The /me guardian page (`/guardian/*`) still asks in older words. When it changes, set `consent_records.notice_version` back to `2026-09-v1` where `consent_type` is `cross_border_transfer`, `notice_version` is `1.0`, `last_channel` is `guardian_link` and `confirmed_at` is before that release. Count first, then change exactly that many. | When Yinka says the guardian page has the new words | Yinka, 27 Dec. |

## Before the safeguarding branch goes live

1. Lydia and Teslim each ring every line and write down what answers, the
   hours, and whether they will speak to a child: 627 and 07030000203
   (NAPTIP), 0800 0333 333 (and whether it helps outside Lagos), 0800 078 7746
   (SURPIN), 0800 800 2000 (Safe Place Nigeria), 0800 800 8001 (Cece Yara). A
   dead line comes out of `me_copy`; Cece Yara goes in only if it answers and
   takes calls from children.
2. Merge main in, and point migration 0208 at 0207 if that merged first.
3. Straight after the deploy, add both reviewers. Until then an entry is kept
   and logged as having nobody to tell:
   `python -m nevo.safety.reviewers add "Name" address`.
4. Each reviewer signs in at https://api.nevolearning.com/safeguarding and turns
   notifications on. On an iPhone, first Share, then Add to Home Screen.
5. Try one made-up entry from a test learner end to end: both emails, both
   phones, the bucket `safeguarding-records` made and private, the opening
   logged. A push has only been tried as far as Google accepting it.

Changing `AUTH_SESSION_PEPPER` makes the sealed records unreadable, signs
reviewers out and stops their notifications until they turn them on again.

## Done

| Ask | Commit | Date |
|-----|--------|------|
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

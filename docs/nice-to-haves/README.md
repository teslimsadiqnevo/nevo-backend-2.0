# Nice to haves

The master list of improvements we want but are not building yet. One row per
item; the detail sits under the table. Add new items at the bottom of the
table with the next number, and move a row to **Done** (with the commit) when
it ships rather than deleting it.

| # | Item | Area | Where it stands | Why it matters | Rough size |
|---|------|------|-----------------|----------------|------------|
| 1 | [Ask Nevo answers in under 4.5 seconds, every time](#1-ask-nevo-under-45-seconds) | Ask Nevo (/me and school) | 4.2–6.6 s live on 17 Dec, down from 8–12 s | A learner waiting more than a few seconds on a chat answer gives up | 1–2 days |
| 2 | [A lesson upload ready in 90 seconds](#2-lesson-upload-ready-in-90-seconds) | Uploads (/me and school) | About 148 s for a ~30,000-character document on 16 Dec, down from 597 s | The learner waits on this before they can study at all | 2–4 days |

---

## 1. Ask Nevo under 4.5 seconds

**Now (17 Dec, measured live, seed learner, Haiku 4.5):** 4.2–6.6 s end to
end. A question asked from a lesson is the slow case (5.8–6.6 s); one without
a lesson is 4.1–4.3 s.

**Already done (02e87c8, 17 Dec):** the question's safety screen runs beside
the model instead of before it; a plain answer is screened once at the end,
not twice; a /me answer makes no tool round (its context is read in up
front). That took a two-line answer from 7–8 s and a lookup from 10 s.

**Where the time goes now** (one answer, timed step by step):

| Step | Time |
|------|------|
| Database reads before the model starts | 0.5–1.7 s |
| Question screen and model, side by side | 1.7–2.0 s |
| Final safety screen on the answer | 1.4–1.6 s |
| Bookkeeping after (charge, log, recount) | about 0.5 s |

The two screens are Haiku calls of their own and cannot be dropped: nothing
reaches a learner unscreened. So the floor is about 3.5 s and the work is in
the 1–2 s around it.

**What to do, in order of payoff:**

1. **Run the reads before the model at the same time, not one after another.**
   `AskNevoService.ask` builds the context, then the toolset, then the
   conversation so far; the /me context itself makes four reads in a row
   (lessons, progress, revision, the lesson). Each is a round trip from
   Heroku (Dublin) to Render (Frankfurt). `asyncio.gather` them on separate
   sessions. For /me, skip `build_toolset` entirely: there are no tools and
   no other learners to pseudonymise.
2. **Gather the gateway's own reads:** `resolve_context` and
   `prompts.active` are independent. Cache the active prompt template for a
   minute or so.
3. **Bookkeeping after the answer in parallel:** `charge_allowance` and
   `log_interaction` together; and the /me route recounts the allowance
   with three more queries after every answer. Return the units spent from
   the service and work out what is left from the plan already loaded.
4. **Start the question screen at the start of the request**, on the
   question and the conversation so far, so it overlaps the database reads
   as well as the model. The context it would otherwise also read is our
   own stored material, already screened when it was uploaded or answered.
   This one touches the gateway's screening order, so it needs the safety
   tests extended, not just passing.
5. **Lighter lesson context.** A question from a lesson sends up to 3,000
   characters of opening parts; a smaller first slice makes both the model
   and the input screen quicker.

Expected after 1–3: about 4.0 s typical. After 4: about 3.6–3.8 s.

**Done when:** p95 under 4.5 s over 50 live questions, measured through the
public API, with and without a lesson.

## 2. Lesson upload ready in 90 seconds

**Now (16 Dec, measured live, Jumia case study, about 30,000 characters):**
148 s to ready, down from 597 s. The plan is the Claude Doc
"Lesson ready in 90 seconds" (https://claude.ai/artifact/24BKJkgyP69FouYoEUwyAT).

**Already done:** the Zero-Tag retry loop fixed (3ccbf29); extras after
ready, eight parts written at once (e3626e4); depth versions start as each
part is written (14b6f2b); question repair once, not three times (e992154);
gateway slots kept free for learners while uploads run (a987ef3).

**What is left, from that plan:**

- **Fix A** (declined on 16 Dec, still the biggest lever): hints, guided
  questions and guided steps written after ready instead of with the lesson.
  Declined because a check must have its hints from the moment the lesson is
  ready. Proposed 29 Dec instead: write them in separate calls beside the
  depth versions, still before ready.
- **A faster writing model** (`AI_PARSE_MODEL`): Haiku 5.5 was quicker on
  three of four documents but left 3 of 16 parts unusable on 16 Dec. Worth
  trying again as models update; the switch is already there.
- **Depth limit above 12** (left at 12 on 16 Dec on purpose).

**Done when:** a 30,000-character upload is ready in 90 s or less, live,
with no part dropped.

---

## Done

| # | Item | Shipped |
|---|------|---------|
| – | – | – |

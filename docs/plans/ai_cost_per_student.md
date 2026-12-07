# AI cost per student per term: what the logs say, and the method

For Lydia, 7 December 2026. Read from the production database (read-only) on 7 December.

## The short answer

A measured cost per student per term cannot be derived from our call logs today. That isn't a gap in the arithmetic; the logs don't contain what a measurement needs:

1. **No term of real use exists.** Every logged AI call falls between 10 October and 28 November. Most of the spend is one day: 18 October, 1,760 calls and $8.73 recorded, from one account. That pattern is a bulk preparation run during building, not children learning.
2. **No logged call is tied to a lesson or a learner.** All 2,629 text calls have no lesson and no upload on them. The fields that make attribution possible arrived on 20 November and 2 December, and no lesson has been prepared in production since. The only calls carrying a learner are 55 progress narratives.
3. **Images can't be tied to a lesson at all.** Image generation is the largest single cost, and its records carry no lesson.

So neither "$30 to $50" nor "$0.20 per upload" is a measured per-student-per-term figure. The first has no source in our logs. The second is a measured cost per lesson upload for text calls only. It is spread across a class, it leaves out images, and it says nothing about how many lessons a student gets in a term.

## What the logs do show (all-time, production)

| What | Calls | Cost |
|---|---|---|
| Text calls (lesson preparation, marking, narratives), repriced at published rates from logged tokens | 2,629 | $19.77 |
| Images (gpt-image-2) | 82 | $13.61 |
| Image checks (Claude Opus 4.8 and Haiku 4.5) | 272 | $1.73 |
| Spoken audio (YarnGPT) | 201 | not priced in the logs |
| **Total known** | | **about $35** |

The text figure is recomputed from logged tokens because the costs stored with each call before 28 November used the wrong rates: they record $9.98. The tokens are what the provider bills, so the repriced figure is the defensible one.

This $35 is everything Nevo has ever spent on AI, development and testing included. It isn't a per-student figure and shouldn't be divided by the number of accounts: 103 student accounts exist, and most of them are test and seed accounts.

## The method, for when there is data

Per student, per term, everything at published per-token prices applied to logged tokens:

1. **Lesson preparation.** For each lesson the student was assigned that term, take the lesson's preparation cost (text calls with that lesson and no learner, plus that lesson's images and audio). Divide it by the number of students the lesson was assigned to on the school route, or assign it whole on the individual route. This is your rule from 22 November.
2. **Serving.** Add every call logged against that student that term: re-teaches, guidance, marking, Ask Nevo, narratives.
3. **The term** is the school's term dates, not a rolling window.
4. **Report the spread, not only the average:** median, and the 90th percentile student. The average hides the heavy users who decide pricing risk.

`scripts/report_learner_lesson_cost.py` already does steps 1 and 2 for one lesson.

## What has to happen before the number exists

1. **Images carry a lesson.** Done 7 December (migration 0172): every image and audio record made from then on names its lesson, and `scripts/report_learner_lesson_cost.py` adds a lesson's media to its preparation cost. Earlier records stay unattributed.
2. **Audio gets a price.** YarnGPT calls are logged with no cost.
3. **One real term**, or at least a few weeks of a real class, with the above in place. Then the method gives a measured figure with a spread.

Until then, the honest statement for a document is: *"Measured AI cost is about $0.20 of text-model calls per lesson upload, shared across the class, excluding images. Per-student per-term cost will be measured from the first school term of use."*

## Fine-tuning

No model is fine-tuned. Every model Nevo calls is a provider's standard model:

- **Text:** Claude Haiku 4.5, Sonnet 5 and Sonnet 4.6. Gemini 2.5 Flash is configured as a fallback but has never been called.
- **Images:** gpt-image-2.
- **Audio:** YarnGPT.

There is no training code in the repository, no fine-tuned model identifier in the configuration or in any logged call, and no training data export. What tailors the output is the prompts and the rules around them, not trained weights.

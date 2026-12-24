# ADR 0009: A paper-work photo is never stored

- Status: Accepted, signed off by Lydia 12 November 2026
- Date: 2026-11-12
- Owners: Nevo backend team

## Context

The typed, no-camera paper-work route exists (`af516a8`, 30 October):
`POST /api/v1/students/me/lessons/{lesson_id}/paper-work/typed` takes up to
eight step answers, marks them against the approved steps and returns
`countsAsCheckPass` false. §6 of Lydia's 28 October document also asks for a
camera route that reads a photograph of a child's working. Nothing implements
that yet.

A photograph of an exercise book taken in a classroom will catch faces, hands,
other children's work and the school's name. Every day, with nobody intending
it.

This ADR is written before the route, deliberately. The rule is far easier to
hold from the start than to impose on a photo store that already exists and
that something already depends on, and the argument that it is hard to add
later cuts both ways.

## Decision

Nevo reads the working, keeps the step marks, and discards the image. The step
marks are the record, and they are what everything downstream reads, so storing
the photograph buys nothing.

"Never stored" means all of the following, and the list is the decision rather
than a gloss on it:

1. The image is never written to disk.
2. It is never put in the media bucket.
3. It never reaches a backup.
4. It is held for the read and then gone.
5. **It is not kept on a failure either.** A photo Nevo could not read is
   discarded like any other, and the child takes another one. Keeping
   unreadable images to debug with is the loophole that always turns up in
   this rule, and it would mean the photographs we hold are exactly the ones
   that went wrong.
6. No thumbnail, and no cache of our own. Whatever the child's device keeps in
   its camera roll is theirs rather than ours.

Two things are built with the route rather than after it.

**A refusal always leaves a way forward.** This check will refuse good
photographs, the way every check we have does, and a child refused twice with
no route onward is stuck in the middle of a lesson. The camera route falls back
to the typed route.

**The wording when a photo has a person in it** is fixed, and is Lydia's:

> There is someone in this photo, so Nevo has not read it. Take another one of
> just your working.

It says what happened and what to do. Nothing about faces, nothing about
detection, no apology, and no suggestion the child did anything wrong.

## Consequences

The gateway cannot currently send an image at all. `ProviderRequest` carries
`system_instruction` and `user_content: str` and nothing else; the safety guard
reviews images through its own direct call rather than through the gateway. So
reading the working needs image input added to `ProviderRequest` and to the
Claude provider. That is the substantial part of the work, and it is a new
capability rather than a new route.

The person check can reuse `ContentSafetyGuard.check(text, image=...)`, which
already reviews an image and the text inside it. It needs its own phase: the
existing image phases judge pictures Nevo drew, not a photograph of a child's
book, and that phase's policy is Lydia's to word.

Marking reuses the typed route unchanged - same approved steps, same marking,
same `countsAsCheckPass` false.

Because the image never lands anywhere, there is no retention rule to write for
it, nothing for the purge to reach, no object for a subject-access request to
return and nothing in a backup to restore. That absence is the point, and it is
cheaper than any of the controls the alternative would need.

## The model provider does not keep it either

Added 21 December 2026. Not storing the photo ourselves only holds if the
model that reads it does not keep it. Anthropic's
[API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)
page, read on 21 December 2026, says prompts and outputs are not kept by
default, except on Covered Models (Claude Fable and Claude Mythos), which keep
them for 30 days. Nevo has no zero-retention agreement with Anthropic; Teslim
confirmed it runs on the standard policy, and accepted that page as the written
basis rather than waiting for one.

So the rule has three parts:

1. A photo goes only to a Claude model outside the Covered Models. Nevo's
   models today are Sonnet and Haiku.
2. A photo never goes to Gemini. Anthropic's policy says nothing about Google.
3. The Anthropic workspace whose key Nevo uses must not have "Standard data
   retention" (30 days) turned on, because that setting keeps requests to every
   model in it. This is a Console setting the code cannot see, so it is checked
   by hand before the route goes live and whenever the key changes.

Checked on 23 December 2026: Teslim confirmed "Standard data retention" is off
for that workspace. Check it again if the key or the workspace changes.

What the page leaves open: Anthropic may still keep data where the law
requires it or to deal with misuse, and the policy can change. If either
matters later, a zero-retention agreement through Anthropic's sales team is the
stronger basis.

## The route, as built (21 December 2026)

`POST /api/v1/students/me/lessons/{lesson_id}/paper-work/photo` takes the
photo as the request body (JPEG, PNG or WebP, up to 3.5 MB), with the check in
the query string. It is not a multipart form: FastAPI's UploadFile spools
anything over a megabyte to a temporary file on disk. The bytes are held in
memory for one Sonnet call and cleared afterwards, read or not.

One call does both jobs: a photo with a person in it is read no further, and
otherwise each approved step is read as written. Only the lines read are kept,
marked exactly as typed lines are, with `source` `photo`. A page with some
steps unwritten is "Keep going." and nothing is marked; a page that cannot be
read leaves the typed route open. `POST .../paper-work/no-photo` records
Continue without it: no marks, never a pass, shown to the teacher as no photo
for the check and to the child as nothing at all. The child's words are
Lydia's, 21 December.

What counts as a person in the photo is Lydia's rule, 23 December: any face, or
any part of a body other than a hand or fingers holding the page or the pen.
A doubt is a refusal, and a sleeve or forearm that trips it now and then is
accepted, because a false refusal costs a retake.

**Held behind a check on the device (Lydia, 24 December 2026).** The server's
check is made by the model that reads the page, so a photo it refuses has
already been sent to Anthropic once. That is the gap a parent would care about,
so this route does not go live until the app looks for a face on the device and
refuses the photo there, before any upload.

The server check stays behind it. On-device detection on a cheap Android in a
classroom will miss some, so it is a first pass that removes the obvious cases.
Neither check, nor both together, may be described as complete protection, and
"a photo of your child never leaves the device" is only true of the photos the
device check catches.

The device check is built (Yinka, 24 December 2026), and the only code in the
app that can call this route looks for a face first. The route is on the server
from that date so the app can be checked against it. The app's screens stay off
until Lydia has worded them and the team has tried it on real phones, so no
child can reach it before then.

**When Nevo fails, it does not blame the photo.** A reader that errors, times
out or answers in the wrong shape gives a 503, `photo_reader_unavailable`. The
photo is still not kept here; the child's own device holds it and offers to
send it again. The whole read stops at 25 seconds, because Heroku ends a
request at 30.

## How this is held

`tests/test_a_paper_work_photo_is_never_stored.py` fails if the paper-work
module acquires a route that takes an image while also reaching storage, a
media service, or the filesystem. It is written before the route so that the
first change that would break the rule hits it, rather than a reviewer noticing
later or nobody noticing at all.

`tests/test_the_gateway_can_read_an_image.py` fails if an image could reach a
Covered Model or Gemini: both providers refuse before any call is made.

School-admin asks (1 Dec): what's live, route by route

All of this is on main (6a291f3..845f4c7, then 1708861..51d3a87) and goes live when CI deploys on green. Each ask is its own commit. JSON fields are camelCase, as everywhere.

## S45 / S24: notification categories
- Two new categories: `weekly_summary` (the weekly notice, was `attention_summary`) and `safeguarding` (the safeguarding_flag notice, label "Safeguarding").
- Existing notifications were relabelled, and existing attention preferences were copied onto both, so nobody's settings changed silently.

## S53: activation keeps its delivery warnings
- `GET /api/v1/onboarding` state gains `deliveryFailures: [{kind, userId, name}]`, `teacherInvitationsSent` and `parentRequestsSent`.
- They're stored at activation, so a reload still shows them. `deliveryWarnings` (sentences) is now derived from them.
- Done 3 Dec: a Resend that goes out takes its entry off `deliveryFailures` (and its `deliveryWarnings` sentence). A teacher's goes when the invitation email is sent; a child's when a consent request for that child is queued, including through the parent Resend.

## S54: a removed account
- Sign-in, and any request on an old token, answers 401 `account_closed` when the account was removed: a student whose purpose ended, or who was anonymised or purged, or staff who were deactivated.
- `account_paused` stays for a pause only.

## S9: the pay step
- Confirm now just sets `confirmed` and raises nothing.
- New `POST /api/v1/onboarding/pay {plan: "annual" | "per_term"}` raises the invoice at that plan and moves to `awaiting_payment`. Per-term invoices use the term label. It only raises an invoice; nothing is charged.
- Sending the same plan twice is idempotent. Errors:
  - 409 `plan_already_chosen` (with `detail.plan`)
  - 409 `not_confirmed`
- State gains `canChoosePlan` and `plan`.

## S19: Lydia's 25 Nov rulings (server parts)
- L23: onboarding state `imports: [{kind, fileName, rowCount, uploadedAt}]`.
- L75: an editable academic-year default, `currentAcademicSession` on the academic config (YYYY/YYYY, consecutive years). New classes default to it.
- L48: `guardianNames` on each admin Students row.
- L86: see S41.
- L69 (keep the pay step) is S9 above.
- Not done here: L40 (withdraw link) and L16/L41 (photo route wording) are consent and photo territory. L52 (Dublin) is answered: Heroku EU; the database stays in Frankfurt.

## S5 R10: option lists
`GET /api/v1/classes/options` returns `{sections, academicSessions, defaultAcademicSession}`.

## S41: Learning Support hand-over
- The grant accepts `replaceUserId` to hand over from a named holder in one step. Errors: 404 `not_a_holder`, 422 `invalid_handover`.
- Removing, handing over, or deactivating the last administrator who holds Learning Support is refused with 409 `last_admin_learning_support_holder` (L86).
- History rows gain `handedOverToUserId` and `handedOverToName`.

## S55: the learner profile
- The profile read gains `viewerTeaches`, `classNames` and `classes: [{id, name, yearGroup}]`.
- Not changed: a Learning Support holder can still read every child's teaching data. Narrowing that changes what the role is, so it's Lydia's call.

## S31: student record
StudentDetailResponse gains:
- `enrolledAt`
- `addedByUserId` and `addedByName`: null for accounts made before today, because this was never recorded.
- `removedAt`
- `guardians: [{parentLinkId, name, relationship, primaryContact, accountCreated, lastActiveAt}]`

ParentLinkResponse is untouched; it's the consent session's.

## S32: signed-in user
`GET/PATCH /api/v1/users/me` gain `roleTitle` (PATCH it; `""` clears it) and `profileSavedAt` (stamped on every PATCH).

## S33: plan options
Each option on `GET /api/billing/plan-options` gains:
- `label`: "Recommended" or "Flexible"
- `takesEffect`: "Takes effect at the start of your next billing cycle."
- `current`
- `schoolCost`: the school's own cost on that plan at its current headcount

## S34: renaming a class after Confirm
- A rename no longer splits a class: rows are pinned by class id.
- Before this fix, after Confirm the live class kept its old name, a dropped class stayed behind empty, and a merge left children in the old class.
- Now `PATCH /onboarding/classes` and `POST /classes/merges` rename the live class, move children into the target, and archive classes left empty.

## S18: drafting a progress report failed 5xx
- The rest of the drafting path works end to end. The 5xx was the AI step failing (the safety check or the model provider unavailable): the route didn't catch it, so it surfaced as a bare 500.
- `POST /api/v1/exports/iep` now answers:
  - 503 `safety_check_unavailable` or 503 `provider_unavailable`: safe to retry, show "try again later"
  - 403 `content_safety_blocked`
- Each comes with `detail.message`.
- Not confirmed: which of the two failed for your test school. Production logs don't go back far enough. If it repeats, the code now says which.

## T18: signed-in sessions
- `GET /api/v1/auth/sessions` rows gain `device` ("iPhone", "iPad", "Android phone", "Mac", "Windows PC", ...) and `browser` ("Safari", "Chrome", "Edge", "Firefox", ...).
- Both are worked out from the User-Agent at sign-in; the header itself isn't stored. They're null for sessions started before this deploy, or when the User-Agent isn't recognised.
- Not done:
  - City. It needs IP geolocation, and today we keep only a digest of the IP. Locating people (children included) by city is a privacy decision for Lydia.
  - The second-guardian route. It sits in guardian consent, which is the consent session's.

## S27: narrowed lists
- `GET /api/intelligence/flags` and `GET /api/v1/escalations` send the header `X-Narrowed: true|false`. Both lists are bare arrays, so it's a header like `X-Total-Count`.
- Flags: true for a teacher without Learning Support (own classes only).
- Concerns: true for anyone without Learning Support (only concerns addressed to them, or their classes').
- Also fixed: CORS never exposed any response headers, so from the app's origin a browser hid `X-Total-Count` and `X-Has-More` too. All three are readable now.

## S20: password-reset refusal
`POST /api/v1/auth/password-reset/complete` refuses with 400 `detail: {code: "reset_link_invalid", message}`. Used, expired and never-issued links look the same on purpose.

## S56: class on safeguarding entries
`GET /api/v1/safety/events` (and the acknowledge response) gain:
- `classId`
- `className`: the first by name
- `classNames`: all current classes

## S59: teacher first name
`GET /api/v1/teachers` and `GET /api/v1/teachers/{id}` gain `firstName` and `lastName` beside `name`.

## Not taken
- S26 (rights-log counts or state filter) is on `/consents/rights-log` in consent.py, which belongs to the consent session.
- S6 (Dublin) is answered as above.
- S12 waits on Lydia.

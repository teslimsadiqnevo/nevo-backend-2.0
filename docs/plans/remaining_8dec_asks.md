# Yinka's 8 Dec asks: what is left to build

Written 13 Dec 2026. Everything else on the 8 Dec list is live, or waits on Lydia's wording.

Earlier sessions had already built several asks that I listed as open on 13 Dec:
- S19 (the withdraw link)
- S65, S68, S71, S73, S75
- S89, S90, S91
- S122, S124

S77 was built on 13 Dec. Thirteen asks remain.

Each entry below gives what it is, what building it means, its size, and anything that blocks it. Size is a rough guide: **S** is under half a day, **M** about a day, **L** several days.

## Quick to medium

### S99: a category filter on notifications (S to M)
- **The ask:** `GET /api/notifications?category=` with the categories the frames draw (AO-199), and notification preferences filtered by scope (AO-204).
- **To build:** a category on each notification kind, the query filter, and a scope filter on the preferences read.
- **Needs:** Yinka's list of the categories the frames draw. If he doesn't have one, I can propose one from the kinds we send.

### S95: an anonymised adaptation log for the school view (M)
- **The ask:** the adaptation log for admins without children's names (`studentFirstName` is required today). Each row needs its objective, segment and format.
- **To build:** a school-scoped feed with a pseudonymous learner key, and objective, segment and format joined from the lesson.
- **Needs:** nothing.

### S96: a subprocessor register for the Compliance page (S to M)
- **The ask:** a list of the services that handle school data, for admin-insight-074.
- **To build:** a static, versioned register in code, served by `GET /api/v1/compliance/subprocessors`. Each entry gives the name, what it processes, its region, and the date the entry was added.
- **Needs:** someone to confirm the list and regions are true. As things stand: Heroku EU and Render Frankfurt for hosting, the AI providers, YarnGPT, the email sender and Paystack. Lydia may want to approve the wording because schools read it.

### S82: a picture per option and a context paragraph on probe questions (M)
- **The ask:** onboarding draws a picture per option at P1 to P3, and a context paragraph at JSS. `ProbeQuestion` carries neither.
- **To build:** `imageUrl` per option and `context` on the probe item, stored on `ProbeItem`, plus a way to fill them: generated and then safety-checked, or authored.
- **Needs:** a decision on where the pictures come from. Generating them uses the image provider and the safety check, the same as lesson pictures.

## Large

### S78: data for the solver's table, vertical and grid layouts (L)
- **The ask:** each calculation step carries a `working` object, so the app doesn't parse arithmetic:
  - table: headers, rows, and the asked cell
  - vertical: operands, operator, and the place value being asked
  - grid: row and column headers, the cell values, and the asked cell
- **Wanted, not blocking:** a child-words note on each line, each later step's line without its answer, and formula row names.
- **To build:** produce `working` when the lesson is parsed, and backfill existing lessons.
- **Needs:** nothing. Until it ships, those three layouts keep the equation card.

### S93: IEP report views for the SENCo (L)
- **The ask:** names for "Prepared by" and "Reviewed by", an IEP PDF route, the learner's latest report in sections (not one string), a route to edit a staff note, and a "ready to receive" fact on a share target.
- **To build:** names on the export; content stored as sections, with a migration and a read that splits older exports; a PDF using the invoice PDF's approach; a note PATCH; share target readiness.
- **Needs:** nothing.

### S97: billing details (L)
- **The ask:**
  - a purchase-order number and a tax ID
  - each billing contact's name, role and what they receive, with the founding admin as the default
  - the terms agreed at renewal and the new start date
  - a returned or reversed payment state
  - an addition that is actually placed on the invoice (today it is advisory, so "Added to your invoice" would be untrue)
- **To build:** new billing columns, contacts and their roles, renewal terms, a Paystack reversal webhook state, and invoice line items for additions.
- **Needs:** this moves money, so the reversal and invoice-addition parts need care, and your sign-off on how a reversal is handled.

### S98: sign-up and onboarding extras (L, nine separate pieces)
1. a "workspace ready" email
2. the school's name in the confirmation email
3. the SSO provider and place looked up by slug
4. editing a staged row, or deciding a merge again
5. importing after activation
6. an "active this week" figure and a half-term label (SCRUM-39)
7. a bulk signed-form upload (L97). This one may need Lydia: it touches paper forms and ADR 0009.
8. teaching history
9. an email for the admin invite, with its delivery state

Each piece is S to M on its own, so pick which ones you want.

### S114: each level's structure saved as the parse runs (L)
- **The ask:** the upload worker writes the structure once, at `ready_to_assign`, so "Open and steer" has nothing to open while later levels are still running.
- **To build:** the worker writes each finished level, and the upload status read returns them.
- **Needs:** a decision. Design will drop the control if this is too big for launch.

### S117: generated calculation support (L)
- **The ask:** `POST …/calculation-support/generate`, shaped like `calculation-parts/generate`, which writes the explanation, mini-steps and re-asks from the lesson, with an explicit "nothing usable" outcome for each step.
- **To build:** a prompt, the generation, the safety check, and the review flow, which already exists for support teachers write themselves.
- **Needs:** nothing. It uses the AI provider.

### S118: Drive and OneDrive listed with the teacher's own account (L)
- **The ask:** a connect flow for each teacher, and a file list that uses that teacher's token. Today the school's credential is used, so Lydia's L150 keeps the import off.
- **To build:** OAuth connect for Google and Microsoft per teacher, encrypted token storage, and changing `list_files` to take the user.
- **Needs:** OAuth app scopes per user, set by you in the Google and Microsoft consoles.

## Waiting on someone else (not counted above)
- **S94 (reports):** waits on Lydia's L148 for the unit.
- **S101 (school-to-parent email stream):** design may drop the row.
- **The waiting parts of S19:** the photo route's words, and two confirmations.

## Suggested order

- S99 and S96 are quick wins for Yinka.
- S95 is next.
- S78 matters most to children: it is what the solver draws.
- Then S117 and S93.
- S97, S98, S114 and S118 depend on you choosing which parts are needed for launch.

# Frontend asks, as of 1 Dec 2026

Yinka's "Open asks for Teslim, 28 Nov" artifact, pasted by Teslim on 1 Dec.
Numbers match the 19 Nov asks doc. Status column is the backend's.

| # | Status |
|---|---|
| S30, S39, S36 (parentAccountReady), S29 | Done 30 Nov (90772ae) |
| S42 | Done 1 Dec (39d41d5): one consent per request; no two-type link was ever sent on production |
| S6 / S19 item 10 (Dublin) | Answered 1 Dec: the app runs in Heroku EU (Dublin) and that is the move. The database stays on Render, Frankfurt (also EU); Teslim is not moving it |
| S62, S5 R9, S61, S36 (2), S44, S57, S58 | Done 1 Dec (2472a1f..63f3345) |
| S19 item 8 / T20 (withdraw link, L40) | Parked 1 Dec: L40's full wording is not in the repo. Open: is the link sent in the consent receipt or issued on request, and which app path opens it. A draft API sits on branch claude/s19-withdraw-link-l40, not deployed |
| S36 (1), S64 | Wait on Lydia |

## Top priority: S42, parents can't consent (done)

Since 4 Nov (ef7745c), school activation requested consent_types=DEFAULT_REQUESTED_CONSENT (data_processing and cross_border_transfer). The parent page refuses a request that asks about more than one thing (Lydia ruled each is answered separately). Lydia's L108 (1 Dec): data processing alone at activation; cross-border transfer asked as its own request, answered separately, on the same screen design.

## Next, in order

- **S19** Server parts of Lydia's 25 Nov rulings. (1) L69: keep the headcount-and-cost step (S9). (2) L25 and (3) L26: confirm invitations carry several classes each with a subject, and Reports year groups apply the privacy floor. (4) L23: store the staff import's file name and row count. (5) L75: an editable academic-year default. (6) L86: refuse removing the last admin Learning Support holder. (7) L48: guardians' names on the admin Students list. (8) L40: the parent withdraw link (T20): seven days, single use, recorded against its consent. (9) L16 and L41: the photo route's wording. (10) L52: the move to Dublin.
- **S5** R9: a distinct answer for a dead consent link when the parent has already consented, with confirmedAt, so the app can offer sign-in instead of "ask the school for a new link". R10: option lists for class sections and academic sessions.
- **S9** The onboarding pay step (Lydia kept it, L69). Confirm sets confirmed and raises nothing; a new POST /onboarding/pay {plan: annual or per_term} raises the invoice at that plan and moves to awaiting_payment.
- **S25** A learner's completed lessons, all-time, on the learner-profile read, by the backend's definition of completed (R8). For "Profile built from N lessons".
- **S22** Declare the roster observations' window, e.g. observationWindowDays: 30. Document the route's 403 class_students_forbidden.
- **S23** GET /api/v1/students/{id}/sessions/{sessionId}/attempts for a teacher or admin with access. Per attempt: the question as asked, the child's answer, Nevo's mark, verificationStatus, submittedAt and the latest override. (Teacher correcting a mark, L67; the write is already live.)
- **S24** A notification category of its own for safeguarding_flag, value safeguarding (label "Safeguarding").
- **S18** Drafting a progress report (POST /api/v1/exports/iep) fails 5xx for the test school. The page shows the failure's reference.
- **T18** Device and browser, and city, on each signed-in session; and the second-guardian route.
- **S31** Student record: enrolment date; when a removed student was removed and who added them. Each guardian: relationship, primary contact or not, last active. Not on StudentDetailResponse or ParentLinkResponse today.
- **S32** Signed-in user: a role title, and when the profile was last saved (CurrentUserResponse, ProfilePatch).
- **S33** Each plan option: the Recommended or Flexible label, the "takes effect at the start of your next billing cycle" line, and the school's cost on that plan (BillingPlanOptionResponse has only perStudentRate).
- **S34** Renaming a class after Confirm. At 19 Nov, activation re-derived classes by name, so a rename before activation split the class. Still so?
- **S35** The per-step mechanism in the lesson payload; co-construction is a state of the lesson player and can't start without it.
- **S36 (rest)** (1) A consented link's lifetime: expiresAt is 30 days from the school's send and consenting doesn't extend it. Lydia sets the lifetime once told what backend is comfortable with. (2) request-code ignores expiry, so it works after the GET answers 404.
- **S37** Year-group mastery read (GET /api/v1/reports/year-groups/{label}/concepts/{id}/mastery): when suppressed it still sends learner_count (the real number under five) and reporting_floor. Leave out learner_count, ideally the floor too. Lydia chose counts per level per concept (L102), so no year-group state is needed.
- **S38** Typed paper work: a matched typed submission counts as the check's pass, decided on the server (L94, L103). Today the typed route always answers countsAsCheckPass: false.
- **S40** Transfer question set (C25): (1) a set approval, "One approval covers the set"; (2) replacing one part, "Change one", which reopens the item and re-checks the pairing. Only POST /lessons/{id}/transfer-items/generate exists.
- **S41** Learning Support hand-over to one named holder (e.g. replaceUserId), atomic, recorded as a hand-over, without revoking teachers who also hold it. Also S19(6): the 409 covers only the last holder overall; L86 (at least one administrator holder) is enforced only in the app.
- **S43** SCRUM-354: an upload held at its very first safety check gets reasonCode safety_held, same as one held partway. Give the first check its own code (launch-level).
- **S44** A signal that a withdrawn consent can no longer be restored (e.g. restorable: false once the purge is scheduled or has run). canRestore=false today means "not the guardian who gave it" (SCRUM-306).
- **S45** Teachers' weekly notice (notifications/digests.py:35-58) is filed under attention. Give it its own category; "Weekly summary" governs it (L109). Launch-level.
- **S46** Boredom's step-up (L112 f): a harder item, delivered by the engine, and a way to mark it. Hints open on every miss as elsewhere. ProactiveAction and SegmentAdaptationResponse carry no item; catalogue.py:242 only records step_up signals.
- **S47** Numerical support (quantity before numeral) needs the operands as data; TextContent carries none.
- **S48** Resuming a lesson: which part the child stopped at, as words the screen can show, a call to start again, and whether they stopped at an unpassed check so Continue reopens it.
- **S49** The level reviewed, on RecordReviewResponse.
- **S50** A layout on each calculation step: table, vertical, equation, grid or formula (CalculationScaffold.kind is only bar, array, dots, place_value, number_line).
- **S51** A list of a child's due concepts across all subjects; nextWork returns one.
- **S52** When a teacher withdraws a lesson a child has open online, tell the open session (e.g. on its next save or event). Only an offline copy is caught today.
- **S53** Activation's delivery warnings kept, structured ([{kind: teacher_invitation or parent_request, userId, name}]) and readable after activation, with teacherInvitationsSent and parentRequestsSent. Lydia is placing the failed-send line (L114).
- **S54** A removed account (staff or child) answers 401 account_closed; account_paused stays for a pause. AccountClosedError (auth/errors.py:37) is never raised; auth/service.py:278-288 gives account_paused.
- **S55** Profile read (GET /api/v1/students/{id}/profile): say whether the viewer teaches the child (viewerTeaches) and give the child's class names. Should mastery, sessions and recommendations refuse a Learning Support holder who doesn't teach the child?
- **S60** A class's state per level per concept, decided by the engine (L113), for class insights C09: reached, working or not, plus reading. On top of S29's per-pupil states.
- **S61** Send a parent's consent request again after activation (L114). Teachers' invitations already have Resend.
- **S62** A consent request completed with grantedTypes [] leaves the record PENDING but sets invitation.accepted_at (link used up), creates the parent account, and the GET turns accepted+PENDING into CONFIRMED. Record a decline or "not now" without using up the link or reading as confirmed.
- **S63** Class practicals (C26): (1) a read of a class's practicals; (2) is a practical saved to a class or to the lesson section? (3) the PUT's 422 class_practical_details_required waits on Lydia (L121).

## Smaller fixes

- **S26** A count of parents' requests by state on the rights log, or a state filter.
- **S27** Say when the flags list or teachers' concerns list was narrowed for the viewer (narrowed: true).
- **S28** stop_for_day in the signal catalogue's breakType set.
- **S20** A code on the password-reset refusal (detail.code reset_link_invalid).
- **S6** The move to Dublin (L52).
- **S1** Per class, how many finished and when it was opened, on the lesson page's class-progress read. Not urgent.
- **S12** A second guardian's view: each child's class and whether lessons are open. Only if Lydia wants it.
- **S56** The child's class on each safeguarding entry (or roster row).
- **S57** lastViewedAt on the parent's learning-evidence read, written when D02b opens.
- **S58** (optional) Who resolved a date-of-birth check: parent or school (resolvedBy).
- **S59** A teacher's first name as its own field on the teacher reads.
- **S64** The written consent form (consent/written.py:41-42) wording; waits on Lydia and counsel (L125).

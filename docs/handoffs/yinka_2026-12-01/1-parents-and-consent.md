# Parent and consent asks, 1 Dec: what changed (for Yinka)

All live on nevo-backend-eu once CI is green. Routes are under `/api/v1`. Fields are camelCase.

## S62: a "no" or "not now" no longer uses up the link

`POST /consents/parent/complete` with `grantedTypes: []`:

- The link stays usable, and the parent can come back to it and agree later.
- No parent account is made. On the response, `parentId` is now **nullable** (null after a decline from someone with no account), and `parentAccountCreated` is `false`.
- `declinedTypes` lists what they declined. `confirmedTypes` is empty. No receipt is sent.

`GET /consents/parent/{token}`:

- `status` is now the record's own status for **the type this link asked about**. It used to turn "link used + still pending" into `confirmed`. A cross-border link also used to show data processing's answer; it now shows its own.
- New `declinedAt`: set while the parent's no stands (`status` is still `pending`). It is null once they agree, and null if they never declined. Use it to show "you said not now, you can still agree" rather than the first-time form.
- The link is used up only when something is granted. Granting later clears `declinedAt`.
- Links on production that a past decline had used up have been reopened.

## S5 R9: a dead link when the parent already consented

When a link no longer works (expired, replaced by a newer send, or already used) and everything it asked has been agreed, **both** `GET /consents/parent/{token}` and `POST /consents/parent/complete` answer **410**:

```json
{"detail": {"code": "consent_already_given", "message": "...", "consentTypes": ["data_processing"],
  "confirmedAt": "...", "parentContact": "...", "parentContactMethod": "email", "parentAccountReady": true}}
```

`parentAccountReady` means the same as on the token read: true sends them to sign in, false to the code sign-in. A dead link that was never answered behaves as before: 404 on the GET, 400 `invalid_consent_invitation` on the complete.

## S19 item 8 / T20: the parent withdraw link (L40), parked, two questions for you

Not live. All we have of L40 is "seven days, single use, recorded against its consent", and two things decide how it is built:

1. **Is the link sent in the consent receipt email, or issued on request from the parent's page?** Today the receipt deliberately carries no link.
2. **Which app path should the link open?** For example `/parent/withdraw/<token>`.

Teslim is checking with Lydia too. There is a draft API, not deployed, on branch `claude/s19-withdraw-link-l40`:

- `GET /consents/withdraw-links/{token}` returns `{consentType, studentFirstName, stopsAccess, state: usable|used|expired|already_withdrawn, expiresAt, usedAt}`.
- `POST` to the same path, body `{reason?}`, withdraws that one consent.
  - 409 `withdraw_link_used`.
  - 410 `withdraw_link_expired`.
  - 409 `consent_already_withdrawn`.

Tell us if that shape suits the page. Until then, parents withdraw as now: from their account (`POST /parents/me/consents/withdraw`) or through their consent link.

## S61: Resend a parent's consent request

`POST /students/{studentId}/parent-links/{parentLinkId}/consent-request/resend`, optional body `{consentType}` (default `data_processing`, one type per request).

- Uses the name and contact already on the link. The ids come from `GET /students/{studentId}/parent-links`.
- Answers 202 with the same `QueuedParentConsentResponse` as the first send.
- The new 30-day link replaces any the parent hasn't answered, and the old link stops working.
- 409 `consent_already_given` when there's nothing to ask.
- 409 `parent_already_refused` when the parent refused and isn't contacted again.
- 404 `parent_link_not_found`.
- Same permission as the first send (roster or Learning Support).

## S36 part 2: request-code honours the link's expiry

`POST /auth/parent/request-code` with a `token` now works only while `GET /consents/parent/{token}` would. An expired, revoked or unknown token falls back to the plain contact sign-in, so a parent who already has an account still gets a code. The response is unchanged (202 `sent: true` in every case, so it doesn't reveal accounts).

## S44: restorable

`GET /parents/me/consents` has a new `restorable` on each consent. It is true only for a withdrawn consent whose child has no data purge scheduled, run, or anonymised. `canWithdraw` keeps its meaning ("is this your decision", SCRUM-306), so show "give permission again" only when both are true. `POST /parents/me/consents/restore` now refuses that state with 409 `consent_not_restorable`.

## S57: lastViewedAt

`GET /parents/me/children/{studentId}/learning-evidence` has a new `lastViewedAt`: this guardian's previous visit, null the first time. Each read records a visit. Add `?markViewed=false` to read without recording (for a prefetch or background refresh).

## S58: resolvedBy

On every age-check response (`GET /age-checks`, `GET /age-checks/parent`, school-recheck, parent-reconfirm), a new `resolvedBy` is `"parent"`, `"school"` or null.

- It is null until the check is resolved.
- It stays null for a check whose dates matched first time (`matched` was never resolved).
- Today every resolution is the parent's reconfirmation, because a school recheck clears any earlier one. `"school"` is there for when that changes.

## Not done, waiting on Lydia

- **S36 part 1**: how long a consented link lives.
- **S64**: the written consent form's wording.

## S26: rights-log counts (added later on 1 Dec, b29c070)

`GET /consents/rights-log` takes `status=` (for example `open`) and answers `countsByStatus`, e.g. `{"open": 3, "resolved": 1}`.

- The counts follow `studentId` and `requestType` but ignore `status`, so one read gives the Overview's findings count whatever page or filter you show.
- A status with no requests is absent, not 0.
- Today every request is `open`: nothing on the server resolves one yet.

## T18: add a guardian (D07d, b29c070)

`POST /students/{studentId}/guardians` with `{firstName, lastName, email}` answers 201 with the `ParentLinkResponse` (`accountCreated: true`, `parentId` set).

- It gives the guardian their own parent account, active at once. They sign in with a code to that email (`POST /auth/parent/request-code` with just the contact).
- It asks nobody to consent and records no consent, so it works in all three D07d states, including a child whose consent isn't confirmed yet. It never stands in for that consent.
- The guardian can't withdraw the child: only the guardian who gave a consent can, as today.
- Errors:
  - 409 `guardian_already_linked`: that email is already this child's guardian.
  - 409 `parent_account_conflict`: the email belongs to a staff or learner account.
  - 404 `student_not_found`.
  - 400 `invalid_parent_contact`.
- Same permission as the consent requests.
- Not done: nothing is emailed to the guardian. The admin tells them, or Lydia decides on an email.
- The list for D07d's "two guardians" state is `GET /students/{studentId}/parent-links`, or `guardians` on the student record (S31).

# E16. Ending an owner's access to an object (a sale, a death, an inheritance)

- **Phase:** 2. **Status:** designed with the owner (2026-12-04); O1-O6 implemented in one pull
  request (contract in docs/API.md section 7, "Ending owner access", and section 3 for the
  readings). **Epic issue:**
  [#230](https://github.com/Chemoday/apartment-association-platform/issues/230). Planning record:
  docs/cli_planning/2026-12-04-owner-change.md. Comes from docs/BACKLOG.md B-10.
- **Goal:** when an apartment, a parking space or a garage (epic E14) changes hands, the old
  owner's access ends without one person deciding alone and without a trace, the building is never
  told, and a mistake can be undone.

## 1. Scope

**What it is:** a safeguard on access. It decides who may end someone's owner access to an
object, and it keeps a trace of every change of people that cannot be edited. **What it is not:**
a legal register of ownership. The log records access in the app; owners on paper and heirs
without accounts are not in it. All texts say "owner access", never "owned".

**The problem today.** The chairman alone ends any membership
(`DELETE /auth/users/{id}/memberships/{id}`, or the account close `DELETE /auth/users/{id}`), with
no reason, no second person and no record. `property_memberships` keeps one row per object and
person, and reopening it overwrites `started_at`, so nothing can say who had access when.

**Official polls (epic E3 part B, owner decision).** Part B must keep what the code does today:
a poll's electorate is a snapshot of objects; who may answer for an object is decided by the
caller's *current* membership (`_caller_units` in module `governance`); there is one ballot per
object, and the last answer wins. So while an official poll is open, a new owner may change the
object's ballot and the seller no longer can. Informative polls are not considered. Part B keeps
its own record of legal ownership (it also counts owners without an account) and never reads this
log for that.

## 2. Owner decisions (2026-12-04)

1. **Access protection only,** as above; the minimal volume: anything without a reader today waits
   (section 8).
2. **Who acts:** the chairman proposes ending someone's owner access; a board member confirms or
   rejects. A board member may propose only when every active chairman is a party to the change
   (has an active membership in that object) or absent (section 3). A party never proposes, confirms,
   rejects or corrects.
3. **A sole chairman who is a party** (no other active board member) may still propose, with the
   14-day wait, both e-mails and the pause, and the log marks the proposer as a party.
4. **A board of one is the usual case** in small associations and is accepted knowingly: there the
   safeguards are the wait, the subject's e-mails and the pause.
5. **A pause before erasure:** access ends at once, but an account left empty is erased only 14
   days later, so a mistake can be restored; a wrong record is corrected by a new log row, never by
   editing one. A correction of the record after the erasure needs a second person.
6. **The subject is never told who acted** ("the chairman" or "a board member"). Board members see
   the acting board members by full name in the log, for their internal audit: an extension of the
   board exception in AGENTS.md. The people a change concerns are shown in the log only by the
   masked badge rules (`get_masked_author_badges`), never by name.
7. **When an owner is added** to an object that already has one, the chairman is offered to propose
   ending the existing owners' access ("Is this a sale?"), and the existing owners get one e-mail
   without names. It is also the only signal against a fake co-owner.
8. **A mistaken invitation** (the owner of flat 41 invited to flat 14 in a bulk list) is undone
   alone by the chairman who sent that invitation or confirmed that paper join code, within 72
   hours of the `OPENED` or `REOPENED` log row that act created (never a `RAISED` one: a tenant
   raised to owner is ended only by four eyes), with the e-mail and the pause.
9. **Readings:** a member (owner or tenant) sees an object's readings from the period before their
   membership started (the handover reading) onward; the board and the accountant see all. One
   rule for every member; it ends E8's "the history belongs to the apartment".
10. **If the chairman dies or disappears,** the building is recovered by the installation's
    administrator (`create-chairman --force`, install/README.md); recording a new chairman elected
    by the general meeting in the app belongs to B-9.

## 3. Who may act

Board members are the active `CHAIRMAN` and `BOARD` accounts.
- **Parties:** the subject and anyone with an active membership in that object.
- **Proposer:** a chairman who is not a party; a board member only when every active chairman is a
  party or absent; a sole chairman who is a party when no other board member exists (decision 3).
- **Absent:** the chairman's last activity (`core_users.last_active_at`, a new column, section 4)
  is older than **30 days**. Why 30:
  an active chairman signs in at least once per monthly reading period. No record yet is *not*
  absent; signing out changes nothing. In demo mode nobody signs in, so no chairman is absent.
- **Confirmer and rejecter:** a board member who is neither the proposer nor a party, checked at
  the action under the people lock. A confirmer also held the board role before the request was
  proposed (entering the board counts; a switch between BOARD and CHAIRMAN does not reset it), and
  confirms only once the first e-mail to the subject went out (or it cannot be sent: no address,
  or no e-mail on the installation). Every change of a board role is told to the whole board and
  to the person concerned (`BOARD_ROLE_CHANGED`). Security review RT-04, task 017.
- **A board of one:** when nobody can confirm, the proposer confirms after **14 days**, and only
  after the first e-mail to the subject went out (or it cannot be sent). A board member appointed
  after the proposal does not count: the proposal waits like a board of one.
- **Reading the log:** every board member; never the accountant or residents.

## 4. The model (module `property`, which owns memberships)

- **`property_membership_log`, append-only** (a database trigger forbids changes, as for the
  readings log): one row per membership and transition, ids and codes only. Actions: `OPENED`,
  `REOPENED`, `RAISED`; `ENDED` (one's own end, the end of a tenant); `END_PROPOSED`,
  `END_CONFIRMED`, `END_REJECTED`, `END_CANCELLED`; `ACCOUNT_CLOSED`; `RESTORED`; `CORRECTED`;
  `ROLE_CHANGED`. It records the actor and whether the actor was a party.
- **Reasons:** `SALE`, `DEATH`, `REPRESENTATIVE_CHANGE` (a company changes its representative: never
  a sale), `WRONG_PERSON`, `OTHER`. Codes only, never free text (a free text invites the cause of a
  death). The subject's e-mails carry no reason.
- **`property_membership_end_requests`:** a proposal with its reason, the membership's start it was
  made against, and its state (`PENDING`, `CONFIRMED`, `REJECTED`, `CANCELLED`, `SUPERSEDED`,
  `RESTORED`); one pending request per membership. A confirmation re-checks that the membership is
  still the one proposed (same start, same relation), so a request never ends a later period.
- **The e-mails** are recorded with their attempts in a small `auth` table and sent and retried by
  the invitation queue (docs/ARCHITECTURE.md 4.9) for as long as the account still has an address;
  the board sees each as sent, retrying or without an address.
- **`core_users.last_active_at`** (new): will be written by `auth` at every sign-in and token
  refresh, at most once a day, for staff roles only; never cleaned up while the account lives,
  cleared when the account closes, and listed in docs/VISION.md (the privacy notice of a join
  request is about that request only). A refresh can only make a chairman look present, never
  absent; an absent board member does not count as another confirmer.
- **`core_users.close_due_at`:** set when an end the subject did not make leaves the account
  empty; the clean-up erases the account after it, unless a restore or a new membership came first.
- `property_memberships` is not restructured: the log answers "who had owner access on a date".

## 5. Flows

- **One's own end** ("I no longer have this object"), the normal path for a sale: needs a fresh
  sign-in (the demo header is refused), ends the membership at once, closes an empty account at once (with a
  warning first).
- **A board end:** propose (with a reason), then confirm, reject or cancel. The subject gets
  e-mail 1 at the proposal and e-mail 2 at the confirmation; neither can be switched off.
- **The pause and the restore:** for every end the subject did not make (a board end, the chairman
  or an owner ending a tenant), access ends at once and an empty account is erased 14 days later. A
  restore within 14 days of the end, in every case (also when the account stays open because the
  person keeps another object or a role), gives the membership back with its original start and
  privacy choice; it works by membership, and after 14 days it answers `409
  RESTORE_WINDOW_PASSED`. **Who restores:** a proposer under section 3, alone (it gives back no
  more than the chairman can give by an owner invitation), except that an owner's end of their own
  tenant is restored only by that owner. A restore and the erasure take the same lock, so never
  both succeed.
- **The chairman's account close is not paused** for an account without owner access: it is the
  tool for a taken-over account and for an erasure request, so sessions end, sign-in is blocked and
  the data are erased at once, as today. **An account that holds owner access** cannot be closed
  directly: the chairman's direct paths answer `409 FOUR_EYES_REQUIRED`, and its owner access
  ends through a board end first; the close follows. (See section 9 for the gap this leaves.)
- **A death:** a board end with the reason `DEATH`; after the pause the account is erased and the
  object works on paper (or with its tenants) until an heir is invited. A deceased owner's family
  gets no access of its own (owner decision of E7, docs/epics/E7_LOGIN.md).
- **Adding an owner:** unchanged (an invitation or a paper join code), now logged; decision 7.
- **A mistaken invitation:** decision 8.
- **Role changes** are logged and notify nobody.

## 6. Invariants (each one a test)

1. A pending request changes no access.
2. Owner access ends only by one's own end, a confirmed request, or the undo of a mistaken
   invitation by the chairman who sent it (or confirmed that join code) within 72 hours of its
   `OPENED` or `REOPENED` row, never a `RAISED` one.
3. A party never proposes, confirms, rejects, restores or corrects, except a sole chairman who is a
   party proposing (decision 3) and an owner restoring their own tenant. A confirmer
   is never the proposer, except in a board of one after 14 days with e-mail 1 sent, held the board
   role before the proposal, and confirms only after e-mail 1. Eligibility is checked at the
   action.
4. A confirmation needs a pending request on the same membership period; otherwise nothing changes.
5. Every end supersedes a pending request of that membership; every end of owner access (one's own,
   a confirmed request, the undo) also drops pending owner invitations of that person for that
   object. A tenancy's end leaves them: a tenant may be buying the flat.
6. Every transition writes one log row per membership in the same transaction; rows are never
   updated or deleted.
7. Replaying a membership's rows gives its current state and the current reason of each end.
8. An end the subject did not make never erases the account before its due time; a restore and the
   erasure never both succeed.
9. An empty account sees only its own profile and gets no notices.
10. Absence comes from the last activity only; no record is not absent.
11. A due e-mail is retried until sent or the address is gone, and its state is visible to the
    board.
12. Log rows, e-mails, spans and logs hold no names; the e-mails hold no reason.
13. A member sees readings from the period before their membership started; the staff see all.
14. At most one pending request per membership, also when two board members propose at once.

## 7. Tasks

Pull request 1 (contract first):
- **O1** the contract: docs/SCHEMA.md (the two tables, the `auth` e-mail table, the two
  `core_users` columns, the codes, the trigger), docs/API.md (one's own end; end requests: propose,
  list with the e-mail states, confirm, reject, cancel; the proposer's member list
  `GET /auth/apartments/{id}/memberships`; restore by membership; corrections; the log
  `GET /auth/membership-log`; the empty account in `/me`; the breaking `409 FOUR_EYES_REQUIRED` on
  the chairman's direct paths, also in the "First chairman" note; the errors `END_REQUEST_STALE`,
  `END_REQUEST_PENDING`, `NOT_CONFIRMABLE_YET`, `ACTOR_IS_PARTY`, `BOARD_ROLE_TOO_RECENT` (403), `PROPOSER_NOT_ALLOWED`
  (403), `RESTORE_WINDOW_PASSED` (409), `REAUTHENTICATION_REQUIRED`), the e-mail texts in en, ru
  and et, docs/openapi.json, docs/FRONTEND_GUIDE.md, AGENTS.md (decision 6), install/README.md
  (the recovery note), the part B note in E3.
- **O2** the log: migration (the tables, the trigger, `last_active_at`), the actor in every
  existing path, the replay test.
- **O3** one's own end.
- **O4a** propose (the actors and absence as pure rules), **O4b** confirm and reject (the board of
  one), **O4c** the pause, restore and corrections, **O4d** the notice to existing owners when an
  owner is added, **O4e** the mistaken-invitation undo.
- **O5** reading the log.

Then, in the same pull request (the owner, 2026-12-04: it is small enough):
- **O6** the readings rule (decision 9): contract, then the filter in module `meters`.

## 8. Later (no reader now)

Evidence kinds and the legal date of a sale; an export of the log and a summary for the general
meeting; notices to tenants and on role changes; one request for several objects; four eyes on
adding owners (with E3 part B); a list of changes for the accountant.

## 9. Risks left

- Four eyes is a trace, not a barrier: two colluding board members can end an owner's access.
  The e-mails, the pause and the log remain. One appointed **after** the proposal cannot confirm
  (security review RT-04, owner's option A, task 017): a confirmer must have been on the board
  before the proposal, nobody confirms before e-mail 1 went out, and every change of a board role
  is told to the whole board and the person concerned. **Accepted** (owner, 2026-12-13, question
  014): a chairman who is the board alone and appoints a second account of their own before
  proposing can confirm about a minute after e-mail 1. He could end the access alone after the 14
  days of a board of one anyway, so this only shortens his own wait; a board with another real
  member is told of every board role and sees the log; the loss is access to the app, never the
  ownership. The subject's two e-mails and the log are the trace.
- A mail server that never accepts e-mail 1 (it fails and is retried) holds every confirmation of
  that request; an installation without e-mail, or in demo mode, records it as not sendable.
- A chairman who signs in but does nothing blocks proposals; that is for the general meeting.
- **A taken-over owner account is not locked by the board** (accepted by the owner, 2026-12-04):
  its owner access ends only through four eyes. The owner takes the account back through their own
  e-mail (a sign-in link, a new password, which ends the other sessions); a taken-over mailbox is
  not covered.
- Without an e-mail address the subject gets no notice; a broken mail server delays the
  self-confirm in a board of one (it waits for e-mail 1).
- A returning member sees readings only from their new start (the rule of decision 9).
- The chairman alone still adds owners until E3 part B; the e-mail to existing owners (decision 7)
  is the signal.

## 10. Frontend work (notes for the handoff)

- One's own end in the profile, with a re-sign-in and a warning when the account would close.
- The board's list of pending requests (with the e-mail states), the propose form from an object's
  members, the confirm and reject screen with the wait shown, restore and correct actions, the
  log page.
- When an owner is invited to an object that has one: "Is this a sale?" with the current owners.
- The empty-account screen (the erasure date). Shorter reading histories for new members (O6).

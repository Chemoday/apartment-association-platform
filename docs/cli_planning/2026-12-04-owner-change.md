# 2026-12-04: Ending an owner's access to an object (epic E16, from B-10)

A record of a planning session with the coding agent (Claude Code CLI) and three agents it ran at
the owner's request. Documentation only. The design is in docs/epics/E16_OWNER_CHANGE.md.

## 1. How it ran
- The owner asked for two agents to plan B-10 by debating it from opposite sides, then write one
  plan together and hand it to the CTO reviewer.
- **The debaters:** one for practice and law (how sales, inheritance, co-ownership and tenancies
  really happen in an association; abuse by a chairman), one for engineering and risk (the data
  model, history, access, privacy, races, the cost across modules). Two rounds of positions and
  attacks, then a joint plan written by the engineer and signed off by the other.
- **The CTO review** found the plan argued from votes while building an access trace, gave board
  members powers they do not have today, erased accounts at once with no way to correct a record,
  and had a request that could end a later membership period. The owner then decided the open
  questions; the plan was rewritten twice and re-reviewed until the CTO found it ready.

## 2. What the debate settled
- Adding a new owner and ending the old one are separate steps; the buyer never waits.
- Access always follows the moment it was recorded, never a back-dated legal date.
- The normal path for a sale is the owner ending their own access; four eyes is for the rest,
  including the chairman's account close (otherwise it is a bypass).
- An append-only log with ids and codes only, so erasing a person still works.
- The building is never told; nothing about owners reaches the general meeting or the accountant
  for now.
- Not built: shares, uploads of deeds or certificates, register lookups, splitting a month's
  readings at the handover date, asking the old owner for consent.

## 3. The owner's decisions
Recorded in the epic page, section 2: access protection only and the minimal volume; the chairman
proposes with a board member as substitute; a sole chairman who is a party may still propose; a
board of one accepted knowingly; a 14-day pause before erasure with restore and correction; no
names to the subject, full names for the board; a prompt and an e-mail when an owner is added; a
72-hour undo of the chairman's own mistaken invitation; readings from the period before a member
joined; recovery from a lost chairman by the administrator, elections later (B-9).

## 4. Questions the owner raised
- **What if the chairman sells or dies?** Selling: the chairman ends their own owner access and
  keeps the role; a handover gives the role to the elected successor first (the app refuses to
  leave the building without a chairman). Dying or disappearing: only the administrator's
  `create-chairman --force` recovers the building today; recording an election in the app is B-9.

# Epics

An epic is a large feature made of several tasks. Each epic has a page here (design and
decisions, written before the code) and a GitHub issue with the label `epic` that holds the task
checklist. Each task gets its own issue; an epic (or a part of one) goes into one branch and
one pull request, with the contract and the code of each task in their own commits.

| Epic | Phase | Page | Status |
|---|---|---|---|
| E1 Notifications | 2 | [E1_NOTIFICATIONS.md](E1_NOTIFICATIONS.md) | in-app, e-mail, Telegram, WebPush and reminders done (N2-N6), unsubscribe done (N8); mobile push (N7) next |
| E2 Billing and accounting export | 2 | [E2_BILLING_EXPORT.md](E2_BILLING_EXPORT.md) | idea |
| E3 Governance and voting | 2-3 | [E3_GOVERNANCE_VOTING.md](E3_GOVERNANCE_VOTING.md) | part A done (V1 polls, V2 results, V3 notifications); part B (official decisions) after its planning session |
| E4 IoT readings API | 2 | in docs/ROADMAP_MVP.md | idea |
| E5 Bulk import of apartments and owners | 2 | in docs/ROADMAP_MVP.md | covered by E13 R3 and R4a-R4c |
| E6 Meter readings from a photo | 2-3 | [E6_METER_PHOTO_READING.md](E6_METER_PHOTO_READING.md) | proposed (2026-11-30): the second capability of the AI layer of E15; owner decisions D1-D12 and an evaluation on real photos before the endpoints |
| E7 Login | 2 | [E7_LOGIN.md](E7_LOGIN.md) | done (A1-A5): sessions, e-mail link, invitations, password |
| E8 Apartment profiles | 2 | [E8_APARTMENT_PROFILES.md](E8_APARTMENT_PROFILES.md) | done: P1 apartment cards, P2 board-apartment threads, P3 their notifications, P4 board micro-forum; frontend in the frontend backlog |
| E9 Building issue tracker | 2 | [E9_ISSUE_TRACKER.md](E9_ISSUE_TRACKER.md) | done: I0 building settings, I1 the tracker, I2 the board's work, I3 notifications; photos (I4) after shared file storage |
| E10 Maintenance calendar and log | 2 | [E10_MAINTENANCE_CALENDAR.md](E10_MAINTENANCE_CALENDAR.md) | part A done (M1-M3, #111; the yearly report, #132); part B (equipment, contractors) later |
| E11 Shared file storage | 2 | [E11_FILE_STORAGE.md](E11_FILE_STORAGE.md) | designed (2026-11-12), done (#126, #128, #129); signed containers come with E3 part B, meter photos with E6. Foundation for photos (E9 I4, E6), documents and signed ballots (E3 part B) |
| E12 External building data providers | 2-3 | [E12_EXTERNAL_BUILDING_DATA.md](E12_EXTERNAL_BUILDING_DATA.md) | designed (2026-11-14), X0 docs; an open umbrella: core phases X1-X5 once for every country, countries added over time (EE first); country pages in [docs/external_providers/](../external_providers/README.md) |
| E13 Rollout of a new association | 2 | [E13_ROLLOUT.md](E13_ROLLOUT.md) | designed (2026-11-18), R0 docs; the simplest install on the association's own VPS, R1-R6 before the pilot (R4c may follow it), the setup wizard is R7; filling the building (R3) and connecting the residents (R4a-R4c) designed 2026-11-21 |
| E14 Objects of several kinds | 2 | [E14_OBJECT_KINDS.md](E14_OBJECT_KINDS.md) | designed and reviewed by three CTO reviews (2026-11-25), K0 docs; parking spaces and garages as objects of their own, members reached by kind; five PRs: K1a refactoring; K1+K4 model; K2+K2b targets; K3+K5 forum and views; K6 demo |
| E15 AI layer and translation of user content | 2 | [E15_AI_TRANSLATION.md](E15_AI_TRANSLATION.md) | PR 1 done (#217, 2026-11-30): the AI layer (module `ai`, `common.ai_google`) and the translation of posts, comments, issue reports and polls on a click, on dev; the gateway provider (T3) later; the chat (T4) dropped (owner, 2026-12-04) |
| E16 Ending an owner's access to an object | 2 | [E16_OWNER_CHANGE.md](E16_OWNER_CHANGE.md) | done (2026-12-04, #242, #243) from B-10: a log that cannot be edited, four eyes on ending owner access, a 14-day pause before erasure, readings from the period before a member joined (O1-O6); frontend items #077-#080 handed over |
| E17 Operations readiness | 2 | [E17_OPERATIONS_READINESS.md](E17_OPERATIONS_READINESS.md) | done (2026-12-05): one edge network per installation, fewer container rights, pinned images (PR 1); health of each part behind a key (PR 2); start-up and migrations (PR 3); backups R6 (PR 4); secrets from files and the release contract (PR 5); operator commands with `--json` and `test-mail` (PR 6) |

Background for these choices: [docs/cli_planning/2026-10-31-post-course-epics.md](../cli_planning/2026-10-31-post-course-epics.md)
and [docs/cli_planning/2026-11-01-login-and-profiles.md](../cli_planning/2026-11-01-login-and-profiles.md) (E7, E8, N8),
[docs/cli_planning/2026-11-08-issue-tracker.md](../cli_planning/2026-11-08-issue-tracker.md) (E9),
[docs/cli_planning/2026-11-08-maintenance-calendar.md](../cli_planning/2026-11-08-maintenance-calendar.md) (E10),
[docs/cli_planning/2026-11-12-file-storage-and-backups.md](../cli_planning/2026-11-12-file-storage-and-backups.md) (E11),
[docs/cli_planning/2026-11-14-external-building-data.md](../cli_planning/2026-11-14-external-building-data.md) (E12),
[docs/cli_planning/2026-11-18-rollout.md](../cli_planning/2026-11-18-rollout.md) (E13),
[docs/cli_planning/2026-11-25-object-kinds.md](../cli_planning/2026-11-25-object-kinds.md) (E14),
[docs/cli_planning/2026-11-30-ai-translation.md](../cli_planning/2026-11-30-ai-translation.md) (E15),
[docs/cli_planning/2026-11-30-meter-photo-reading.md](../cli_planning/2026-11-30-meter-photo-reading.md) (E6),
[docs/cli_planning/2026-12-04-owner-change.md](../cli_planning/2026-12-04-owner-change.md) (E16).

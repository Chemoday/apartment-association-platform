# REST API Specification (FastAPI `/api/v1`)

All responses include `X-Trace-Id` header populated by OpenTelemetry middleware for observability correlation.

**Machine-readable contract:** [`docs/openapi.json`](openapi.json) (OpenAPI 3.1), generated from the app. Build the frontend against it; this file explains the rules behind it.
- Every endpoint lists its error statuses, and each status lists its possible `error_code` values. All errors use the `ErrorResponse` schema (section 0).
- Meter values are strings with a pattern in both directions (`"1254.100"`); numbers are rejected.
- TypeScript types: `npx openapi-typescript docs/openapi.json -o src/api/schema.ts`.
- Interactive docs of a running instance: `/docs` (Swagger UI), `/redoc` and `/openapi.json`, only where `ENVIRONMENT` is `local`, `dev` or `test`; elsewhere they answer `404` and the contract is this file and `docs/openapi.json`.
- After any API change, regenerate the file with `uv run python -m src.app.openapi`; `tests/app/test_openapi.py` fails while it is out of date.

## 0. Authentication & Error Format

Error `message` texts are **English only**. They are meant for developers and logs; the frontend shows localized texts chosen by `error_code`. The backend contains no Russian at all: author badges are English too (`Apt. 14`, `Chairman`).

Every `/api/v1` endpoint requires an authenticated user, except `GET /api/v1/demo/users` (section 5), `GET /api/v1/operating-mode` (section 18), the service contacts `GET /api/v1/property/contacts` (section 1), the Telegram webhook (section 6, called by Telegram with its own secret), the one-click unsubscribe of section 6 (authorized by the token in its link) and the sign-in endpoints of section 7 *(planned, E7)*:
- `Authorization: Bearer <jwt>`: HS256 token with `sub = <user uuid>` and `exp`. It is accepted only when `JWT_SECRET_KEY` is configured. *(Planned, E7:)* the key becomes required; the app issues the token at sign-in (section 7) with the claims `sid` and `auth_time` and a lifetime of 15 minutes, and rejects a token whose session was revoked. Tokens without `sid` (minted by tests) are accepted only with `AUTH_ALLOW_SESSIONLESS_TOKENS=true`.
- `X-Demo-User-Id: <user uuid>`: accepted only when `DEMO_MODE_ENABLED=true` (local Docker, tests and the public demo). If both headers are sent, the Bearer token wins. It never authenticates the account endpoints of section 7.

All errors share one JSON shape, `{"error_code": "...", "message": "...", ...extra}`:

| Status | `error_code` | When |
| :--- | :--- | :--- |
| 401 | `NOT_AUTHENTICATED` / `INVALID_TOKEN` / `UNKNOWN_USER` | No credentials, a bad or expired token, or an unknown or inactive user (sent with `WWW-Authenticate: Bearer`) |
| 400 | `INVALID_LINK` | A sign-in or invitation link that is unknown, used, expired or no longer applies (section 7) |
| 403 | `FORBIDDEN`, `NOT_ELIGIBLE` | Authenticated, but the building role or a membership flag (e.g. `can_submit_readings`) does not allow it; `NOT_ELIGIBLE`: not allowed to answer a poll |
| 404 | `NOT_FOUND`, `MEMBERSHIP_NOT_FOUND`, `METER_NOT_FOUND`, `PERIOD_NOT_FOUND`, `READING_NOT_FOUND`, `POST_NOT_FOUND`, `COMMENT_NOT_FOUND`, `NOTIFICATION_NOT_FOUND`, `APARTMENT_NOT_FOUND`, `POLL_NOT_FOUND`, `ISSUE_NOT_FOUND`, `MAINTENANCE_TASK_NOT_FOUND`, `LOG_ENTRY_NOT_FOUND`, `EXPORTER_NOT_ENABLED` | Unknown route, a resource that does not exist or is not visible to you, or a disabled plugin |
| 409 | `ANOMALY_CONFIRMATION_STEP_1/2`, `PERIOD_CLOSED`, `PERIOD_LOCKED`, `PERIOD_NOT_IN_REVIEW`, `WRONG_PERIOD`, `INVALID_PERIOD_TRANSITION`, `READING_SET_BY_BOARD`, `LATER_READING_EXISTS`, `COMMENTS_DISABLED`, `POST_NOT_DELETABLE`, `POST_NOT_EDITABLE`, `COMMENT_NOT_EDITABLE`, `POST_NOT_HIDEABLE`, `COMMENT_NOT_HIDEABLE`, `POST_HIDDEN`, `EDIT_WINDOW_CLOSED`, `POLL_NOT_DRAFT`, `POLL_NOT_OPEN`, `RESULTS_NOT_AVAILABLE`, `ISSUE_NOT_EDITABLE`, `ISSUE_ENDED`, `INVALID_ISSUE_TRANSITION`, `TASK_ARCHIVED`, `INVALID_TASK_TRANSITION`, `OCCURRENCE_CLOSED` | The request is valid, but conflicts with the current state |
| 405 | `METHOD_NOT_ALLOWED` | The route exists but not for this HTTP method |
| 413 | `REQUEST_TOO_LARGE` | The request body is larger than the backend's limit for the route (`max_bytes`; "Request body limits" below) |
| 422 | `VALIDATION_ERROR`, `READING_BELOW_PREVIOUS`, `REASON_REQUIRED`, `ESTIMATE_OUT_OF_RANGE`, `INVALID_TARGET`, `INVALID_AUTHOR_APARTMENT`, `APARTMENT_HAS_NO_RESIDENTS`, `PREFERENCE_MANDATORY`, `INVALID_DEADLINE`, `POLL_HAS_NO_ELECTORATE`, `INVALID_ANSWER`, `INVALID_LOCATION`, `INVALID_DUPLICATE` | Invalid input; for `VALIDATION_ERROR` the details are in `errors` (at most the first 50). Free-text fields reject control characters, e.g. NUL |
| 429 | `RATE_LIMITED` | A limit of the table "All limits" below: `retry_after_seconds` in the body and the `Retry-After` header say when to try again; `reason`, where the section names one, says which limit |
| 500 | `INTERNAL_SERVER_ERROR` | Unhandled error; the body carries `trace_id` |
| 503 | `READ_ONLY` | The installation is read-only for maintenance (section 18): every write is refused, except signing in and out; reads work |
| 503 | `SERVICE_BUSY` | The server is overloaded for a moment (no database connection came free, or a statement or lock wait ran past its time limit); `retry_after_seconds` and the `Retry-After` header say when to try again. Past the server's limit of requests at once, a request gets a bare `503` with a plain-text body instead, like the edge's bare `413` |
| other | `HTTP_<status>` | Any other framework-level HTTP error |

**Phone numbers.** Every phone the API accepts carries its country code: it starts with `+`
and may contain digits, spaces, `-` and parentheses, at most 32 characters. Text pasted from a
contact list is read in plain characters first (NFKC: full-width digits and `+`; any Unicode
space counts as a space and any dash as `-`; invisible direction marks are dropped), and
pasted text longer than 128 characters is refused. The server checks
that the number can exist (the numbering plans of the `phonenumberslite` library) and stores and
returns it in E.164 form: `+372 5765 4321` becomes `+37257654321`. The server never adds a
country code; the client lets the person pick the country (by default the country of the
building: `country_code` of the invitation preview and of the join lookup, section 7) and sends
the whole number. A number without `+`, or one that cannot exist, is
`422 VALIDATION_ERROR`.

**Request body limits (deployed environments).** The edge proxy in front of the backend
(docs/DEPLOYMENT.md, "Resource limits and disk hygiene") accepts at most **1 MB** (1,000,000
bytes) of request body on every route, and more only on upload routes (4 MB for
`POST /api/v1/issues/{id}/photos`, 20 MB for `POST /api/v1/documents`, epic E11) and on the
setup wizard (8 MB for `POST /api/v1/setup/csv`, `.../check` and `.../apply`, epic E13 R7: the
chairman's spreadsheet and up to 10000 rows) and on the bulk invitations (2 MB for `POST
/api/v1/auth/invitations/bulk` and `.../bulk/preview`, so their list of 1 MiB fits in its JSON). A
larger body is cut off at the limit and answered
`413` with an **empty, non-JSON body** (no `error_code`, no `trace_id`), because the backend never
gets to answer it. Upload routes check `Content-Length` themselves before reading and answer
their own JSON errors below the edge limit; every backend cap stays at or below the edge limit in
decimal bytes. **The backend enforces the same limits itself** (local Docker, which has no edge,
included): a body whose `Content-Length`, or whose bytes as they arrive, exceed the route's limit
is answered `413 REQUEST_TOO_LARGE` with the usual JSON and `max_bytes`, before any route reads
it; the photo and document uploads keep their own checks and errors (`FILE_TOO_LARGE`, section
12). Behind the edge the edge's bare `413` comes first; the backend's limit only matters where
the backend is reached directly.

**A large JSON body needs a sign-in first.** On the setup routes and the bulk invitations above,
a request without a validly signed access token (or, in demo mode, `X-Demo-User-Id`) is answered
`401 NOT_AUTHENTICATED` (`INVALID_TOKEN` for a token that is not valid) before its body is read,
so nobody who is not signed in can make the server read and parse megabytes. The session and the
role are checked by the route as before.

Section 12 (uploaded files) adds `UPLOAD_INTERRUPTED` (400), `UPLOADS_DISABLED` (403),
`UPLOAD_TIMEOUT` (408),
`IDEMPOTENCY_KEY_REUSED`, `UPLOAD_REMOVED` (409), `LENGTH_REQUIRED` (411),
`FILE_TOO_LARGE` (413), `UNSUPPORTED_MEDIA_TYPE` (415), `INVALID_IMAGE`, `IMAGE_TOO_LARGE` (422),
`STORAGE_QUOTA_EXCEEDED` and `STORAGE_LOW_DISK` (507), and reuses `RATE_LIMITED` (429).

Section 7 adds `INVALID_CREDENTIALS`, `SESSION_EXPIRED` (401), `CSRF_CHECK_FAILED`, `REAUTHENTICATION_REQUIRED` (403), `SESSION_NOT_FOUND`, `INVITATION_NOT_FOUND`, `USER_NOT_FOUND` (404), `EMAIL_ALREADY_REGISTERED`, `TENANT_LIMIT_REACHED`, `INVITATION_ALREADY_PENDING`, `INVITATION_ACCEPTED`, `INVITATION_NO_LONGER_VALID`, `LAST_CHAIRMAN` (409) and `PASSWORD_TOO_WEAK` (422); it reuses `RATE_LIMITED` (429) of section 6. `INVALID_CREDENTIALS`, `REAUTHENTICATION_REQUIRED` and `PASSWORD_TOO_WEAK` exist since A5.

Epic E16 (section 7, "Ending owner access") adds `ACTOR_IS_PARTY`, `PROPOSER_NOT_ALLOWED`, `BOARD_ROLE_TOO_RECENT` (403), `END_REQUEST_NOT_FOUND`, `LOG_ENTRY_NOT_FOUND` (404), `FOUR_EYES_REQUIRED`, `END_REQUEST_PENDING`, `END_REQUEST_STALE`, `NOT_CONFIRMABLE_YET`, `NOT_OWNER_ACCESS`, `UNDO_WINDOW_PASSED`, `NOT_UNDOABLE`, `RESTORE_WINDOW_PASSED`, `NOT_RESTORABLE`, `NOT_CORRECTABLE` (409).

The service contacts (section 1) add `CONTACT_NOT_FOUND` (404), `CONTACT_LIMIT_REACHED` (409) and `CONTACT_INCOMPLETE` (422).

Section 14 (the building chat) adds `CHAT_DISABLED` (409) and reuses `FORBIDDEN` (403), `INVALID_AUTHOR_APARTMENT` (422) and `RATE_LIMITED` (429).

Section 15 (translation of user content, epic E15) adds `OWN_CONTENT`, `TRANSLATION_DISABLED` (403), `SOURCE_NOT_FOUND` (404), `NOTHING_TO_TRANSLATE`, `TEXT_TOO_LONG` (422) and `AI_UNAVAILABLE` (503), and reuses `RATE_LIMITED` (429).

Section 1 ("Building register facts", epic E12) adds `REGISTRY_NOT_ENABLED`, `REGISTRY_BUILDING_NOT_FOUND` (404), `NO_REGISTRY_PROPOSAL` (409) and `REGISTRY_UNAVAILABLE` (503).

### All limits

Every limit that a person, an apartment or the installation can reach, in one table (owner
decision, backend task 018). They live in three places, by who may change them:

- **code**: a constant against abuse, changed only by a release (the file named);
- **server**: a setting of the installation (`.env`, docs/DEPLOYMENT.md), set by its operator for
  its hardware and package;
- **building**: a building setting the chairman changes (section 9), within its bounds.

A limit counted in a window is a **sliding** window: the oldest counted action leaves it after the
window, and `retry_after_seconds` says when. The section of each row has the details.
`tests/core/test_limits_table.py` fails when a limit (a name with `PER_`, or a `_COOLDOWN`) is not
in this table with its file and value.

| Limit | Value | Counts | Kind | File | Section |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `LINKS_PER_EMAIL_AND_IP_PER_HOUR` | 5 | sign-in links asked per address and IP per hour (silent) | code | `src/modules/auth/policies.py` | 7 |
| `LINKS_PER_EMAIL_PER_DAY` | 20 | sign-in links asked per address per day (silent) | code | `src/modules/auth/policies.py` | 7 |
| `LINKS_PER_IP_PER_HOUR` | 20 | sign-in links asked per IP per hour (silent) | code | `src/modules/auth/policies.py` | 7 |
| `REDEEMS_PER_IP_PER_HOUR` | 20 | link redeem attempts per IP per hour | code | `src/modules/auth/policies.py` | 7 |
| `INVITATIONS_PER_INVITER_PER_HOUR` | 10 | invitations and resends per inviter per hour | code | `src/modules/auth/policies.py` | 7 |
| `PASSWORD_FAILURES_PER_EMAIL_AND_IP` | 5 | wrong passwords per address and IP in a day, then a growing delay | code | `src/modules/auth/policies.py` | 7 |
| `PASSWORD_FAILURES_PER_IP` | 30 | wrong passwords per IP in a day, then a growing delay | code | `src/modules/auth/policies.py` | 7 |
| `PASSWORD_FAILURES_PER_EMAIL_PER_DAY` | 100 | wrong passwords per address in a day, then only an e-mail link signs in | code | `src/modules/auth/policies.py` | 7 |
| `JOINS_PER_IP_PER_HOUR` | 20 | lookups and submits of the public join page per IP per hour | code | `src/modules/auth/policies.py` | 7 |
| `BULK_INVITATIONS_PER_APARTMENT_PER_DAY` | 2 | bulk invitations per apartment in 24 hours | code | `src/modules/auth/invitations/bulk.py` | 7 |
| `MAX_APARTMENTS_PER_ISSUE` | 2000 | apartments in one issue of join codes | code | `src/modules/auth/schemas.py` | 7 |
| `AUTH_INVITATION_MAILS_PER_HOUR` | 30 | invitation e-mails the queue sends per installation per hour | server | `src/core/config.py` | 7 |
| `MAX_TENANTS_PER_APARTMENT` | 3 | active tenants plus pending tenant invitations per apartment | server | `src/core/config.py` | 7 |
| `CONTACTS_PER_BUILDING` | 50 | service contacts of a building | code | `src/modules/property/schemas.py` | 1 |
| `REGISTRY_CALLS_PER_DAY` | 10 | calls to the public building register per installation and UTC day | server | `src/core/config.py` | 1 |
| `MAX_METERS_PER_TYPE` | 4 | meters of one type per apartment in a building template | code | `src/app/filling/draft.py` | 1 |
| `READING_CHANGES_PER_METER_PER_DAY` | 10 | one resident's changes of one reading in 24 hours, the first entry not counted (`reason: READING_CHANGES`); board corrections are not limited | code | `src/modules/meters/policies.py` | 2 |
| `POSTS_PER_HOUR` | 60 | posts of one author per hour (`reason: POST_LIMIT`); emergencies and what the maintenance calendar publishes are neither limited nor counted | code | `src/modules/communication/policies.py` | 4 |
| `POSTS_PER_DAY` | 300 | posts of one author in 24 hours (`reason: POST_LIMIT`) | code | `src/modules/communication/policies.py` | 4 |
| `COMMENTS_PER_MINUTE` | 30 | comments of one author per minute (`reason: COMMENT_LIMIT`) | code | `src/modules/communication/policies.py` | 4 |
| `COMMENTS_PER_HOUR` | 600 | comments of one author per hour (`reason: COMMENT_LIMIT`) | code | `src/modules/communication/policies.py` | 4 |
| `THREAD_NOTICE_COOLDOWN` | 15 minutes | one external notice (e-mail, Telegram, push) per person: of all the threads of an apartment for a resident's message, of the one thread for the board's; the feed keeps every message | code | `src/modules/notifications/policies.py` | 6 |
| `LINK_CODES_PER_HOUR` | 5 | Telegram link codes per user per hour | code | `src/modules/notifications/policies.py` | 6 |
| `LINK_ATTEMPTS_PER_HOUR` | 10 | Telegram link attempts per chat per hour | code | `src/modules/notifications/policies.py` | 6 |
| `MAX_PUSH_DEVICES` | 10 | active push devices per user | code | `src/modules/notifications/policies.py` | 6 |
| `BALLOT_CHANGES_PER_POLL_PER_DAY` | 10 | one person's changes of a ballot in 24 hours (`reason: BALLOT_CHANGES`) | code | `src/modules/governance/policies.py` | 8 |
| `MAX_VALUES_PER_REQUEST` | 50 | building settings changed in one request | code | `src/modules/building_settings/service.py` | 9 |
| `REPORTS_PER_APARTMENT_PER_DAY` | 3 | issue reports per apartment in 24 hours (`issues.reports_per_apartment_per_day`, 1 to 20) | building | `src/modules/issues/settings.py` | 10 |
| `URGENT_PER_APARTMENT_PER_DAY` | 1 | urgent issue reports per apartment in 24 hours (`issues.urgent_per_apartment_per_day`, 1 to 5) | building | `src/modules/issues/settings.py` | 10 |
| `MAX_PHOTOS_PER_ISSUE` | 3 | photos of one issue | code | `src/modules/issues/policies.py` | 10 |
| `FILES_USER_MB_PER_DAY` | 20 | megabytes of photos one resident stores in 24 hours (`reason: DAILY_LIMIT`) | server | `src/core/config.py` | 12 |
| `FILES_QUOTA_MB` | 2048 | the room of an association for files | server | `src/core/config.py` | 12 |
| `MAX_BODIES_PER_USER` | 2 | uploads of one account received and re-encoded at once (`reason: BUSY`) | code | `src/modules/files/service.py` | 12 |
| `FAILED_UPLOADS_PER_DAY` | 20 | failed uploads of one account in 24 hours (`reason: FAILED_ATTEMPTS`) | code | `src/modules/files/service.py` | 12 |
| `PER_MINUTE` | 30 | chat messages of one person per minute | code | `src/modules/chat/policies.py` | 14 |
| `PER_HOUR` | 600 | chat messages of one person per hour | code | `src/modules/chat/policies.py` | 14 |
| `AI_TRANSLATION_USER_CALLS_PER_HOUR` | 30 | translations one person asks for per hour (`reason: USER_HOURLY`) | server | `src/core/config.py` | 15 |
| `AI_TRANSLATION_USER_CHARS_PER_DAY` | 20000 | characters translated for one person per day (`reason: USER_DAILY`) | server | `src/core/config.py` | 15 |
| `AI_TRANSLATION_CHARS_PER_MONTH` | 0 | characters translated per installation and month, 0 for none (`reason: INSTALLATION_MONTHLY`) | server | `src/core/config.py` | 15 |

### Author badge rules (`property.policies.format_author_badge`)
| `privacy_display_mode` | With apartment | Without apartment context |
| :--- | :--- | :--- |
| `APARTMENT_ONLY` (default) | `Apt. 14` | Role label: `Chairman` / `Board` / `Accountant` / `Resident` |
| `INITIALS` | `I. P. (Apt. 14)` | `I. P.` |
| `FULL_NAME` | `Ivan Petrov (Apt. 14)` | `Ivan Petrov` |

- **With an apartment**, the mode is that membership's mode. If the author is no longer a member of that apartment, `APARTMENT_ONLY` is used, because nobody consented to show the name there.
- **Without an apartment context** (e.g. a board notice), the mode is the *most private* of the author's memberships, so consenting to be named in one apartment never reveals the name anywhere else. A user with no membership (e.g. an external accountant) always shows the role label.

`role_badge`: `BOARD` for `CHAIRMAN` / `BOARD` building roles (this takes precedence, so neighbours know they are talking to the board), `ACCOUNTANT` for accountants, otherwise `OWNER` for owners and `RESIDENT` for tenants and residents.

The object in a badge is named by its kind, short and the same in every language: `Apt. 14`, `P14` for a parking space, `G12` for a garage (`I. P. (G12)`, `Ivan Petrov (G12)`). The letter and the number are written without a space; a number that already starts with the letter, in any case, is shown as it is (`G12`, `g12`, `P-012`); `1G` is `G1G`.

### Objects of several kinds (epic E14)
An "apartment" of the API is an object of ownership of any kind: `APARTMENT`, `PARKING` (a parking space) or `GARAGE`. Each is an apartment ownership of its own, with its own share and vote; one person may hold several, and an owner of a parking space or a garage may have no apartment. The names of the API stay (`apartment_id`, `apartment_number`).
- **`apartment_kind`** (`APARTMENT`, `PARKING`, `GARAGE`) stands next to `apartment_number` in every view that names an object by number, so two objects with the number `1` can be told apart: the memberships of `GET /property/me`, the apartment list and card of the board, the people list (`GET /auth/users`), the connection overview, invitations (the preview, the list, the bulk result), join codes (issued, listed, the public join page), join requests and decisions, the meters dashboard, the readings and the consumption of one object, and the matrix. Notification `params` carry it too (section 6).
- **`entrance`, `floor` and `area_m2` may be `null`** wherever an object is returned. An `APARTMENT` always has all three; another kind never has an entrance, and its floor (may be negative: an underground parking is floor -1) and its area are optional.
- **Order:** apartments, parking spaces, garages; then entrance (none last) and the number in natural order by code point (`2`, `10`, `14`, `14A`, `14a`).
- **Texts** of notifications and e-mails name the object by kind in the recipient's language ("garage 12"), never "apartment G12".
- The demo building has two parking spaces and a garage (section 5, epic E14 task K6), and the demo user switcher (`GET /demo/users`) lists the objects of each user with their kinds.

---

## 1. Profile & Privacy Settings (`property`)

### `GET /api/v1/property/me`
Returns the current user's role, apartments, permissions, and active privacy display mode.
The payload never contains the raw `full_name`, `email` or `phone`, not even the user's own. Names appear only inside a `preview_badge`, and only to the degree the chosen display mode reveals them.

**Response 200 OK:**
```json
{
  "user_id": "uuid",
  "building_id": "uuid",
  "building_role": "USER",
  "privacy_display_mode": "APARTMENT_ONLY",
  "memberships": [
    {
      "membership_id": "uuid",
      "apartment_id": "uuid",
      "apartment_number": "14",
      "apartment_kind": "APARTMENT",
      "entrance": 2,
      "floor": 4,
      "relation_type": "OWNER",
      "can_submit_readings": true,
      "can_view_bills": true,
      "can_vote": true,
      "privacy_display_mode": "APARTMENT_ONLY",
      "since": "2026-10-01T09:00:00Z",
      "preview_badge": { "display_label": "Apt. 14", "role_badge": "OWNER" }
    }
  ]
}
```
`since` is when the membership started; reopening an ended membership sets it to that moment. Board threads of the apartment started before it are not visible to the member (section 4).

`"account_close_due_at": "2026-12-18T10:00:00Z" | null` (epic E16): set while the account has no active membership and no staff role because someone else ended its last one; the account is erased at that time unless the board restores the membership (section 7, "Ending owner access"). `null` otherwise. An account in this state sees only its own profile: this endpoint and `PATCH /me/locale`. Every other route that needs a sign-in answers `403 FORBIDDEN`, except the account endpoints of section 7 (sessions, sign-out, the password, accepting an invitation); the public ones (the service contacts) stay public. It gets no notices: none is made for it, and an alert it got before is not followed by its "resolved" (task 017).

The payload also has `"locale": "et" | "ru" | "en" | null`: the language of notifications sent outside the app (`null` = the instance default). It is not personal data.

`"shared_access": true | false` (epic E14): whether the caller's memberships open the shared spaces of the association, the documents (section 13) and the issue tracker (section 10). Every membership does, except a `TENANT` of a `PARKING` or a `GARAGE` (the least access: what is addressed to their object, their kind or everything, and the conversation with the board). It counts memberships only; the staff keep what their role gives (an accountant keeps the documents). The client hides what such a person cannot open, and handles `403` anyway.

Ended memberships are not listed. Memberships are in the order of objects (section 0, "Objects of several kinds": apartments first, then entrance and the number in natural order: `2`, `10`, `14`, `14A`); `entrance` and `floor` are `null` where the object has none. The top-level `privacy_display_mode` is the most private mode across the memberships (`APARTMENT_ONLY` when there are none); it is the mode used when the user acts without an apartment context. Only memberships of apartments in the user's own building are returned.

### `GET /api/v1/property/building`
The association and its building, for the app header and the dashboard. Any user of the building.
```json
{
  "building_id": "uuid",
  "name": "KÜ Sõpruse 12",
  "registry_code": "80123456",
  "address": "Sõpruse pst 12, Kristiine, 10615 Tallinn",
  "country_code": "EE",
  "reading_deadline_day": 4,
  "apartment_count": 6,
  "entrance_count": 2,
  "heated_area_m2": "329.20",
  "object_counts": { "APARTMENT": 6, "PARKING": 0, "GARAGE": 0 },
  "registry_facts": null
}
```
- `registry_code` is the association's code in the commercial register, `null` until it is entered.
- `apartment_count`, `entrance_count` and `heated_area_m2` are computed from the objects of kind `APARTMENT` only. `heated_area_m2` is the sum of their `area_m2`, a decimal string with 2 places (`"0.00"` without apartments); common areas, parking spaces and garages are not included. `object_counts` has the number of objects of every kind (0 for a kind the building has none of).
- No people in the payload: no chairman name, no contact details.
- `registry_facts`: the building passport from a public register, as the chairman accepted it
  (see "Building register facts" below); `null` while there is none or no register provider is
  enabled. It is the block of the building's country, told apart by `country_code` and `schema`.
  Register data about the building, never about people: its `units` are the register's
  apartments with their areas and are shown to every user of the building on purpose; they are
  never joined with memberships, residents or the app's own apartments (whose list with areas,
  `GET /api/v1/property/apartments`, stays with the chairman and the board).

### Building register facts (epic E12, tasks X1 and X2)
The chairman finds the building in the public register of its country, looks at what the
register says and accepts it; only then do residents see it as `registry_facts`. Design:
docs/epics/E12_EXTERNAL_BUILDING_DATA.md; the fields of a country's block:
docs/external_providers/{country}/building_facts.md (Estonia: `ee/1`).

**Daily quota (S-10, owner decision 2026-11-15):** the register is called rarely, so an
installation makes at most `REGISTRY_CALLS_PER_DAY` calls a day (a server setting, default 10),
search and proposal together, reset at midnight UTC. When it is used up: `429 RATE_LIMITED` with
`reason` `DAILY_LIMIT`, `retry_after_seconds` (until midnight UTC) and a `Retry-After` header; no
call is made. A call counts once it is made, also when the register then fails.

Every endpoint except `DELETE` needs a register provider for the building's `country_code`
(plugin, e.g. `countries.ee.building_registry`), else `404 REGISTRY_NOT_ENABLED`; while there is
none, `registry_facts` is `null` even if a block was accepted earlier. A register that does not
answer in time, or answers something unexpected, gives `503 REGISTRY_UNAVAILABLE`; nothing is
changed then and the client may try again later.

#### `POST /api/v1/property/building/registry/search` (chairman)
`{"query": "Sõpruse pst 12, Tallinn"}` (a body, so the address never appears in a URL or a
trace). Buildings of the register that match: `{"candidates": [{"code": "100000001",
"address": "Harju maakond, Tallinn, ..., Sõpruse pst 12", "kind_label": "EHITISHOONE"}]}`, at
most 10, in the register's order.
- `query`: at most 200 characters, spaces collapsed, then at least 3; omitted or `null`: the
  building's own `address`.
- `code`: the register's id of the building (Estonia: the building register code), passed to the
  proposal below. `kind_label` is the register's own text.
- No match: an empty list.

#### `POST /api/v1/property/building/registry/proposal` (chairman)
`{"code": "100000001"}`: fetches that building from the register and keeps it as the proposal
(replacing an earlier one). Returns the `RegistryState` below.
- `code` that the register does not know: `404 REGISTRY_BUILDING_NOT_FOUND`; a code of the wrong
  form (Estonia: 6-12 digits): `422 VALIDATION_ERROR`.

#### `GET /api/v1/property/building/registry` (chairman and board)
The `RegistryState`:
```json
{
  "accepted": null,
  "accepted_at": null,
  "proposal": {"country_code": "EE", "schema": "ee/1", "...": "..."},
  "proposal_fetched_at": "2026-11-15T10:00:00Z"
}
```
- `accepted`: what residents see as `registry_facts`; `proposal`: fetched, not accepted yet.
  Both are the country's block. Never in a payload: who fetched or accepted.

#### `POST /api/v1/property/building/registry/accept` (chairman)
Makes the proposal the accepted block (the earlier accepted one is replaced) and returns the
`RegistryState`. Without a proposal (or with one that no longer fits its model):
`409 NO_REGISTRY_PROPOSAL`.

#### `DELETE /api/v1/property/building/registry` (chairman)
Removes the accepted block and the proposal (e.g. the wrong building was accepted). `204`. Also
works without a provider, so a block left by a removed plugin can be removed.

#### The Estonian block `ee/1`
As docs/external_providers/ee/building_facts.md: `source` (`register` `EHR`, `building_code`,
`fetched_at`, `attribution`), `building`, `units`, `energy_certificates`, `technical`,
`cadastral_units`. Areas, volumes and heights are decimal strings as the register gives them;
counts are integers; every field may be `null` and every list may be empty. Classified values
are `{"code": ..., "label_et": ...}` with the register's Estonian text: the client translates the
codes it knows and shows `label_et` otherwise.

#### Error codes of this part
| Status | `error_code` |
| :--- | :--- |
| 403 | `FORBIDDEN` |
| 404 | `REGISTRY_NOT_ENABLED`, `REGISTRY_BUILDING_NOT_FOUND` |
| 409 | `NO_REGISTRY_PROPOSAL` |
| 422 | `VALIDATION_ERROR` |
| 429 | `RATE_LIMITED` (search and proposal) |
| 503 | `REGISTRY_UNAVAILABLE` |

### The building of a new installation (epic E13, task R2)
An operator command, not an endpoint: `uv run python -m src.modules.property create-building
--name "KÜ Näide 5" --address "Näide tn 5, Tallinn" [--registry-code 80123456] [--country EE]
[--reading-deadline-day 4]`. It creates the installation's building without the demo seed, so
that `create-chairman` (section 7, "First chairman of a new installation") can invite its first
chairman.
- **Fields** (`property_buildings`, docs/SCHEMA.md section 2), each trimmed, all checked before
  anything is written:
  - `--name`: 1 to 255 characters; `--address`: 1 to 500 characters; each one line of visible
    text (no control characters, tab or line break included, no line or paragraph separator,
    and no invisible format characters such as a right-to-left override or a zero-width space);
  - `--country`: two ASCII letters, stored in upper case, default `EE`; meant as ISO 3166-1
    alpha-2, not checked against the list;
  - `--registry-code`: optional (leave the option out when there is none; an empty value is an
    error); 1 to 20 letters, digits or `-` with at least one letter or digit, and for `EE`
    exactly 8 digits;
  - `--reading-deadline-day`: 1 to 31 (the day of the next month until which readings are open;
    a day past a month's end is its last day), default 4.
- **When it refuses** (no changes then):
  - the installation marker (docs/SCHEMA.md section 6, `core_instance`) does not say a real
    installation: there is no marker yet (start the backend once first) or it says `demo`. In a
    demo anyone could act as the new building's chairman, and the seed never fills a real
    installation, so the two never race;
  - the installation already has a building (one building per installation, docs/BACKLOG.md
    B-1). Two runs at once create one building (an advisory lock).
- **Output and exit codes** (all on standard output): `building <id> created` and 0; an invalid
  field: `error: <option> <what is wrong>` and 2; not a real installation: `error: the
  installation is not marked as a real one ...` and 1; a building exists: `error: the
  installation already has a building` and 1. A missing required option is reported by the
  argument parser on standard error, also with 2. `--json`, and the exit codes of every operator
  command: docs/CONTRACT.md section 5 (result `{"building_id"}`). The command
  publishes no events; the period opener opens the current month's reading period for the new
  building within 10 minutes (section 2, "Monthly periods").

### Looking a building up in the register (epic E13, task R5a)
An operator command for the installer, not an endpoint: `uv run python -m src.modules.property
find-building --address "Näide tn 5, Tallinn" [--country EE]`. It asks the register provider of
the country (section 1, "Building register facts"; enabled through `ENABLED_PLUGINS`) for the
buildings matching the address and prints one line of JSON. It needs no database and stores
nothing; it does not count against `REGISTRY_CALLS_PER_DAY`, which limits the chairman's lookups.
- `--address`: at most 200 characters, spaces collapsed, then at least 3, as `query` of the search
  endpoint below; `--country`: two ASCII letters, default `EE`.
- **Output and exit codes:**
  - `{"status": "found", "candidates": [{"code": "101036416", "address": "Harju maakond, ..."}]}`
    and 0, at most 10 candidates, possibly none;
  - `{"status": "unavailable"}` and 3 when the register does not answer usably;
  - `{"status": "no_provider"}` and 4 when no provider of that country is enabled;
  - an invalid option: `error: <option> <what is wrong>` and 2;
  - with `--json`, the common format of docs/CONTRACT.md section 5 instead (result
    `{"candidates": [...]}`), with the same exit codes.

### Filling the building of a new installation (epic E13, task R3)
Two operator commands, not endpoints (design: docs/epics/E13_ROLLOUT.md section 6a):
`uv run python -m src.app.filling building-template ...` writes a template of apartments and
meters, the chairman fills it in a spreadsheet, and `uv run python -m src.app.filling
import-building ...` lays the building out from it. The template holds no personal data.

**Both refuse** (exit 1, nothing changed) when the installation marker does not say a real
installation (as `create-building`), when there is no building yet (run `create-building`
first), or when the building already has an apartment or a meter: they fill a new building
once; adding apartments later is running administration (E13 R8).

#### `building-template`
`building-template --out <file.csv> (--from-register [<building code>] | --apartments <N>)
[--entrances <ranges>] [--meters <types>] [--no-building-meters]`
- `--out`: the file to write; an existing file is refused (exit 1). `--out -` writes the
  template to standard output instead, and every message of the command then goes to standard
  error (the installer and other tooling run it inside the backend container this way). A file
  that cannot be written (a missing directory, a read-only file system) is `error: --out ...`
  and 2.
- **`--from-register`** drafts from the building's accepted passport block (section 1, "Building
  register facts"), else from its proposal. When the building has neither, the register's
  building code must be given (`--from-register 101036416`): the command fetches that building
  once and keeps it as the proposal, as `POST /property/building/registry/proposal` does. A code
  given for another building than the stored block's is fetched the same way and replaces the
  proposal (the lookup had picked the wrong building), so the draft is always that code's. It does
  not count against `REGISTRY_CALLS_PER_DAY`, like `find-building`. The draft is the parts of
  kind apartment, in natural order of their numbers, with their area and the floor of their
  entrance. Non-residential and common parts are left out (owner, 2026-11-21); a part of kind
  apartment without a printable number (`NUMBER_NOT_TEXT`), with one longer than 32 characters
  (`NUMBER_TOO_LONG`), or with a number already drafted (`NUMBER_REPEATED`), is left out too and
  named in the output (control characters shown as `?`). Areas are written rounded half up to 2
  decimal places. A register that lists no apartment for the building is `error: ...` and 1
  (draft it with `--apartments` instead).
- **`--apartments <N>`** (1 to 1000) drafts apartments `1` to `N` with an empty area and floor.
- **`--entrances <ranges>`**: comma-separated positions in the natural order of the numbers, a
  range `a-b` or one position, e.g. `1-24,25-48`; they must cover every apartment exactly once
  (an overlap, a gap or a position past the last apartment is an error). Without it the
  `entrance` cells stay empty, so the import refuses the file until every apartment has its
  entrance (owner, 2026-11-21: a default of 1 would silently put a building of four entrances
  into one, and notices are sent by entrance).
- **`--meters <types>`**: comma-separated `TYPE[:count]` with a count from 1 to 4, default
  `COLD_WATER,HOT_WATER`; `COLD_WATER:2,HOT_WATER:2` writes two rows of each type per apartment,
  with the locations `1` and `2` (two meters of a type need different locations; the chairman
  may rename them, kitchen and bathroom).
  Types are those of `meters_devices.resource_type` (docs/SCHEMA.md section 3).
- **Building meters:** one row per type of `--meters` for the building's own meter (empty
  `apartment`), unless `--no-building-meters`.
- **The file:** UTF-8 with a byte order mark, `;` as the separator, decimal commas, CRLF, every
  cell protected against spreadsheet formulas (`src/core/csv_safety.py`), the header of the
  template below, one row per meter (apartments first, then building meters), `unit` filled with
  the type's default, the other meter columns empty.
- **Output and exit codes** (standard output, standard error with `--out -`): `template <file>
  written: <A> apartments, <M> meters (<x> apartment, <y> building)` (`<file>` is `-` with
  `--out -`) plus one line per left-out register part (`left out: part <number or "without a
  number"> (<reason>)`) and 0; already filled, no building, not a real installation or an
  existing file: `error: ...` and 1; an invalid option, `--from-register` and `--apartments`
  together or neither, a building without a passport block and no code, a code the register does
  not know or of the wrong form: `error: <option> <what is wrong>` and 2; the register does not
  answer usably: 3; no register provider of the building's country is enabled: 4. With `--json`
  (not with `--out -`): docs/CONTRACT.md section 5.

#### `import-building`
`import-building --file <file.csv | -> [--dry-run]` (`-` reads the file from standard input)
checks the whole file, then writes every
apartment and meter in one transaction, or nothing. `--dry-run` only checks. Two runs at once
fill the building once (an advisory lock).
- **The file:** at most 5 MB and 10,000 rows. UTF-8, a byte order mark skipped; anything else is
  refused with `error: the file is not UTF-8: save it as "CSV UTF-8"` and 2. The separator, `;`
  or `,`, is the one of the header line (tabs are refused with a message that says so). A
  decimal comma is accepted with `;` and inside quoted cells; with `,`, an unquoted `12,5` gives a
  row with too many cells. Empty lines are skipped; cells are trimmed. Empty columns after the
  last one, which a spreadsheet keeps when a column was used and cleared (empty in the header and
  in every row), are ignored. Rows are numbered as the spreadsheet shows them: a line break inside
  a quoted cell does not shift the numbers. A cell that starts with `'` followed by `=`, `+`, `-` or `@` loses the `'`
  (the template's formula guard).
- **The header** (owner, 2026-11-21: as lenient as is safe): the columns are found by name, in
  any order, without regard to case or surrounding spaces. `apartment`, `entrance`, `area_m2` and
  `resource` are required; `floor`, `unit`, `serial_number`, `location`, `initial_value` and
  `max_monthly_delta` may be left out (their cells count as empty). Names are compared without
  case, spaces, `-` and `_` (`Initial value` is `initial_value`). A column of another name (notes)
  is ignored and named in a warning, unless its name begins with the name of a known column that
  the header lacks (other than `unit`): `initial_value (m3)` without `initial_value` is refused,
  because ignoring it would lose that column's data for good, while `floor plan` next to `floor`
  is only ignored. In a file separated by `,` every other column, also an empty one, is refused: a
  decimal comma could move a number into it. A refusal names the missing required columns; a
  column given twice is refused. Header names are printed printable only, at most 32 characters
  and 10 names.
- **A row** is one of:
  - an object's meter: `apartment` and `resource` filled;
  - an object without meters: `apartment` filled, every meter column empty;
  - a building meter: `apartment`, `entrance`, `floor`, `area_m2` and `kind` empty, `resource`
    filled.
- **The kind of an object** (epic E14): the optional column `kind`, after the meter columns, is
  `APARTMENT`, `PARKING` or `GARAGE` (case ignored); empty means an apartment, so a file without
  the column keeps working. A number names an object only together with its kind: `1` and `1`
  of kind `PARKING` are two objects, and the meters of a row belong to the object of its kind and
  number. A parking space or a garage has no entrance (an `entrance` on it is a problem of the
  row), its `floor` is optional and stays empty without one (never 1), and its `area_m2` is
  optional. Two numbers of one kind whose labels collide are refused, compared without case
  (`PARKING` `1` and `P1` are both `P1`; `P1` and `p1`). The register check compares the
  apartments only, and the default limit of a building meter grows with every object.
- **Apartment columns:**
  - `apartment`: 1 to 32 characters of one line of visible text (the rule of `create-building`);
    every row of one apartment repeats the same `entrance`, `floor` and `area_m2`; two numbers
    that differ only in case, spaces or leading zeros (`14A` and `14a`, `14 A` and `14A`, `01`
    and `1`; a zero after a digit or after `.`, `,`, `/` or `-` counts: `1.05` and `1.5` are two
    numbers) are
    an error of the later row, never two apartments;
  - `entrance`: a whole number from 1 to 99, required for an apartment;
  - `floor`: a whole number from -5 to 200, empty means 1 for an apartment;
  - `area_m2`: required for an apartment, greater than 0, a decimal point or comma, rounded half up to 2 decimal
    places (the output counts how many were rounded), at most 999999.99.
- **Numbers** (`area_m2`, `initial_value`, `max_monthly_delta`) may group their thousands with
  spaces, as a spreadsheet shows them (`12 345,5`, also with a no-break space); any other
  separator of thousands (`12.345,5`) is refused, because it cannot be told from a decimal
  point.
- **Meter columns:**
  - `resource`: one of the types above;
  - `unit`: empty takes the type's default; it must fit the type (table below);
  - `serial_number`: optional, at most 100 characters (set later by the chairman, E13 R8); a
    number that a spreadsheet turned into an exponent (`1,23457E+16`) is an error that says to
    format the column as text;
  - `location`: optional, at most 100 characters, empty means `Main`; two meters of one type in
    one apartment, or two building meters of one type, need different locations (compared
    without case);
  - `initial_value`: optional, at least 0, at most 3 decimal places, at most 999999999.999. Empty
    means the meter has no known start: its first reading starts it (section 2, "A meter without
    a start");
  - `max_monthly_delta`: optional, greater than 0, at most 3 decimal places; empty takes the
    default below. A building meter carries the whole building, so its default is the larger of
    the table's building value and twice the apartment value for every apartment of the file
    (a building of 150 apartments: cold water 2 x 25 x 150 = 7500).

| Type | Default unit | Units allowed | Default `max_monthly_delta`, apartment / building |
| :--- | :--- | :--- | :--- |
| `COLD_WATER` | `m3` | `m3` | 25 / 500 |
| `HOT_WATER` | `m3` | `m3` | 15 / 500 |
| `GAS` | `m3` | `m3` | 50 / 1000 |
| `ELECTRICITY` | `kWh` | `kWh`, `MWh` | 1000 / 20000 (in `MWh`: divided by 1000) |
| `HEAT` | `kWh` | `kWh`, `MWh` | 2000 / 100000 (in `MWh`: divided by 1000) |

- **Output and exit codes** (standard output, row numbers and counts only, never cell values
  other than the column name): every problem as `row <n>: <column>: <what is wrong>` (row 1 is
  the header), then `error: <count> problems, nothing written` and 2; refusals as above and 1;
  success: `checked: <A> apartments, <P> parking spaces, <G> garages, <M> apartment meters, <B>
  building meters, <R> areas rounded` with `--dry-run` (the apartment meters are the meters of
  every object), else `imported: ...` with the same counts, and 0. Before that line,
  warnings that never stop the import: `warning: column(s) ignored: <names>`, and, when the
  building has a register passport block and its provider is enabled, a check against the
  register (owner, 2026-11-21): `warning: the register lists apartments the file does not have:
  <numbers>`, `warning: the file has apartments the register does not list: <numbers>` (a shop
  added by hand), and `warning: apartment <number>: area <file> m2, the register says
  <register> m2` when they differ by more than 1 m2 and 2 %. At most 10 numbers per line (`and
  <n> more`), at most 20 area lines. A file without
  any object and without other problems is `error: the layout has no apartments`. The command
  publishes no events; the period opener has already opened the current month for the building
  (section 2, "Monthly periods"), and its new meters are due a reading in it.

### Setting up the building in the app (epic E13, task R7)
The setup wizard: the first chairman lays the new building out in the browser, with the same
rules as the commands above (design: docs/epics/E13_ROLLOUT.md, "The setup wizard (R7)"). The
server keeps no draft: the browser holds the rows, asks for a draft, checks them as often as it
likes, and sends them all with `apply`, which writes everything in one transaction or nothing.
Afterwards the building is filled; changes are running administration (E13 R8).

(Requires role: `CHAIRMAN`; anyone else `403 FORBIDDEN`.) Every `POST` below answers
`409 SETUP_NOT_OPEN` (with `state` and `reason` as in `GET`) unless the setup is `OPEN`. Nothing
of the rows reaches a log line; logs carry counts and codes only.

**A row** is one row of the template, its cells as text by column name, exactly as in the CSV
(decimal comma or point, empty for none), so a number never travels as a float:
```json
{"ref": 3, "cells": {"apartment": "14", "entrance": "1", "floor": "4", "area_m2": "45,36",
                     "resource": "COLD_WATER", "unit": "m3"}}
```
- `ref`: a whole number from 1 to 1000000 that names the row in problems (the frontend's row
  number; for an uploaded file, its spreadsheet row). Two rows may not share one.
- `cells`: only the template's columns (`apartment`, `entrance`, `floor`, `area_m2`, `resource`,
  `unit`, `serial_number`, `location`, `initial_value`, `max_monthly_delta`, `kind`); a missing
  column is empty; each value at most 200 characters. Another key is `422 VALIDATION_ERROR`.
- At most 10000 rows per request, and the request body stays within the edge's 8 MB (section 0:
  an ordinary table of 10000 rows is far below it; very long cells in a very large table are
  refused there with a bare `413`). The meaning of the cells is the template's (above).

#### `GET /api/v1/setup`
```json
{
  "state": "OPEN",
  "reason": null,
  "register": {"enabled": true, "has_block": false},
  "columns": [{"name": "apartment", "required": true}, {"name": "kind", "required": false}],
  "resources": [{"type": "ELECTRICITY", "units": ["kWh", "MWh"], "default_unit": "kWh",
                 "default_limit": "1000.000", "building_default_limit": "20000.000"}]
}
```
- `state`: `OPEN` (a real installation whose building has no object and no meter yet), `FILLED`
  (it has any; a building meter alone counts) or `NOT_AVAILABLE` with `reason`
  `DEMO_INSTALLATION` (no installation marker of a real installation: demo data, or the
  installation was never started for real) or `NO_BUILDING`. `reason` is `null` otherwise. The
  chairman's dashboard offers the wizard while the state is `OPEN`.
- `register`: `enabled` when a register provider of the building's country is on; `has_block`
  when the building has a register block (accepted or proposed, section 1, "Building register
  facts"), so `source: "REGISTER"` can draft from it. The wizard finds the building through
  those endpoints (their daily quota applies); the draft itself never calls the register.
- `columns`: the template's columns in order, with the four required ones
  (`apartment`, `entrance`, `area_m2`, `resource`).
- `resources`: every meter type, its units (the first is the default) and its default
  `max_monthly_delta` for an apartment and for a building meter, as decimal strings, from the
  table above.

#### `POST /api/v1/setup/draft`
```json
{"source": "COUNT", "apartments": 48, "entrances": "1-24,25-48", "parking": 10, "garages": 2,
 "meters": "COLD_WATER,HOT_WATER", "building_meters": true}
```
Answer `200 {"rows": [row, ...], "left_out": [{"number": "1", "reason": "NON_RESIDENTIAL"}]}`:
the rows of `building-template` with the same options, refs `1, 2, ...` in order.
- `source`: `REGISTER` drafts the apartments of the building's register block (`apartments` must
  be absent), `COUNT` the apartments `1` to `apartments` (1 to 1000, required with it).
  `left_out`: the register's parts that are not taken, as `building-template` lists them
  (`NON_RESIDENTIAL`, `COMMON`, `OTHER`, `NO_NUMBER`, `NUMBER_NOT_TEXT`, `NUMBER_TOO_LONG`,
  `NUMBER_REPEATED`), always empty for `COUNT`.
- `entrances`, `meters`, `building_meters` (default `true`): as `--entrances`, `--meters`
  (default `COLD_WATER,HOT_WATER`) and `--no-building-meters`. Without `entrances` the
  entrance cells stay empty and `check` reports them.
- `parking`, `garages`: 0 to 1000 each (default 0): that many objects of the kind, numbered `1`
  to `N`, one row each with `kind` set and no meter (they get meters in the table if they have
  any), after the apartments and before the building meters.
- `422 SETUP_DRAFT_INVALID` with `reason`: `INVALID_ENTRANCES` or `INVALID_METERS` (and
  `message`, the command's text), `NO_REGISTER_BLOCK` (no block yet: find the building first),
  `REGISTER_EMPTY` (the block lists no apartment: draft by count), `TOO_MANY_ROWS` (the draft
  would have more than the 10000 rows `check` accepts: fewer meters or objects); `404 REGISTRY_NOT_ENABLED`
  for `REGISTER` without a provider of the building's country.

#### `POST /api/v1/setup/draft/csv`
The same body; the answer is the draft as the template file (`text/csv; charset=utf-8`,
`Content-Disposition: attachment; filename="building-template.csv"`, the format of
`building-template`), for a chairman who prefers a spreadsheet. The same errors.

#### `POST /api/v1/setup/csv`
The chairman's own file, uploaded as it is: the request body is the file's bytes
(`Content-Type: text/csv`) with a `Content-Length`, at most 5 MiB (5242880 bytes). The transport
is checked like the uploads of section 12, before the file is read: no `Content-Length` is
`411 LENGTH_REQUIRED`, a larger one `413 FILE_TOO_LARGE`, a body cut off `400 UPLOAD_INTERRUPTED`,
one slower than the upload time limit `408 UPLOAD_TIMEOUT`. It is read like `import-building` reads it (UTF-8 with
or without a byte order mark, `;` or `,`, the column names found without case, spaces, `-` and
`_`, extra columns ignored with `;`), and nothing is checked or written yet.
Answer `200 {"rows": [row, ...], "ignored_columns": ["notes"]}` with each row's spreadsheet row as
`ref`. A file that cannot be read as a whole: `422 INVALID_FILE` with `reason` and `row` (or
`null`) and the English `message`:
`NOT_UTF8`, `TAB_SEPARATOR`, `EMPTY`, `BAD_HEADER` (a required column missing or a column
twice), `COLUMN_LIKE_KNOWN` (a column named like a missing known one), `EXTRA_COLUMNS` (a `,`
file with columns outside the template), `CELL_COUNT`, `CELL_TOO_LONG` (a cell of more than 200
characters, the limit of a row's cell), `TOO_MANY_ROWS` (more than 10000), `UNREADABLE`
(`TOO_LARGE` is the command's: here the transport check answers `413` first).

#### `POST /api/v1/setup/check`
Body `{"rows": [row, ...]}`. Writes nothing. Answer:
```json
{
  "ok": false,
  "problems": [{"ref": 3, "column": "area_m2", "code": "NOT_A_NUMBER",
                "message": "a number with a decimal point or comma is needed", "details": {}}],
  "warnings": [{"code": "AREA_DIFFERS", "numbers": ["14"], "area_m2": "54.36",
                "register_area_m2": "45.36"}],
  "counts": {"apartments": 48, "parking": 10, "garages": 2, "apartment_meters": 96,
             "building_meters": 2, "rounded_areas": 0}
}
```
- `ok`: no problem; then `apply` would write `counts` (all zero while there are problems).
- `problems`: every problem of every cell, in row order; `ref` 0 is the layout as a whole.
  `column` is the cell's column. `message` is English (the command's text); the frontend shows
  its own text by `code`, with `details`:

| `code` | `details` | Meaning |
| :--- | :--- | :--- |
| `REQUIRED` | | the cell is required for this row |
| `NOT_WHOLE_NUMBER` | | `entrance`, `floor` |
| `NOT_A_NUMBER` | | `area_m2` and the meter values |
| `OUT_OF_RANGE` | `minimum`, `maximum` | `entrance` 1..99, `floor` -5..200 |
| `TOO_MANY_DECIMALS` | `places` | a meter value with more than 3 decimal places |
| `TOO_LARGE` | `maximum` | above the largest value |
| `NOT_POSITIVE` | | `area_m2`, `max_monthly_delta` must be greater than 0 |
| `NOT_ONE_LINE` | | a line break or an invisible control character |
| `TOO_LONG` | `maximum` | more characters than allowed |
| `NOT_FOR_BUILDING_METER` | | an object cell in a row without `apartment` |
| `UNKNOWN_KIND` | `allowed` | `kind` not one of the kinds |
| `ENTRANCE_NOT_ALLOWED` | | a parking space or a garage has no entrance |
| `SAME_NUMBER` | `row` | the number of that row, written differently |
| `SAME_LABEL` | `row`, `label` | the same label as that row (`P1`) |
| `OBJECT_DIFFERS` | `row` | entrance, floor or area differ from that row of the same object |
| `UNKNOWN_RESOURCE` | `allowed` | `resource` not one of the types |
| `UNIT_NOT_ALLOWED` | `allowed` | the type does not allow this unit |
| `SPREADSHEET_EXPONENT` | | a serial number turned into an exponent by a spreadsheet |
| `DUPLICATE_LOCATION` | `row` | two meters of a type at one place need different locations |
| `NO_OBJECTS` | | the layout has no object (`ref` 0) |

  `row` is the `ref` of the other row; `minimum`, `maximum` and `allowed` are as the table
  above says (numbers as decimal strings, `allowed` a list).
- `warnings` never stop `apply`; only with a register block of an enabled provider, apartments
  only: `REGISTER_HAS_MORE` (`numbers` the register lists and the rows do not have),
  `NOT_IN_REGISTER` (`numbers` of the rows the register does not list, a shop added by hand),
  `AREA_DIFFERS` (one per apartment, by more than 1 m2 and 2 %: `numbers` with its number,
  `area_m2` and `register_area_m2`).

#### `POST /api/v1/setup/apply`
The same body. It checks the rows again, and the setup again under the filling lock, then lays
the building out in one transaction. Answer `200 {"counts": {...}}` as in `check`. Problems:
`422 LAYOUT_INVALID` with `problems` as in `check`, nothing written. Filled meanwhile (another
tab, the command): `409 SETUP_NOT_OPEN`. Like the command, it publishes no events; the new meters
are due a reading in the current month.

### Service contacts (backend task 007)
Contacts of the services residents call: the emergency dispatch, the elevator, the plumber,
the management and so on. The chairman keeps the list; **anyone may read it without signing
in**, so the page before sign-in and the dashboard show the same list. The backend returns a
plain list; the client lays it out. A contact describes a service, never a resident: the client
warns the chairman in the form that a phone typed here becomes public.

The contact object (`ServiceContact`):
```json
{
  "contact_id": "uuid",
  "kind": "EMERGENCY_DISPATCH",
  "name": "Elevator rescue 24/7",
  "phone": "+3726001234",
  "details": "Mon-Fri 8-17, info@example.com",
  "position": 0
}
```
- `kind`: `EMERGENCY_DISPATCH` | `ELEVATOR` | `PLUMBER` | `ELECTRICIAN` | `HEATING` |
  `LOCKSMITH` | `MANAGEMENT` | `OTHER`. The client translates the kind by its key; `name` and
  `details` are the chairman's own text and are never translated.
- `name`: required, 1-120 characters (free text, section 0).
- `phone`: `null`, a number with its country code (section 0, "Phone numbers": stored and returned
  in E.164), or a **short service number** of 3 to 6 digits without `+` (`112`, `1343`), stored
  as typed. Either form can be dialled as `tel:<phone>`.
- `details`: `null` or free text of at most 500 characters, line breaks kept: opening hours, an
  e-mail address, a website, what the service is for. The client may make links of what it
  recognises; the backend does not parse it.
- A contact has a `phone`, `details` or both. A contact of kind `EMERGENCY_DISPATCH` must have a
  `phone`. Otherwise `422 CONTACT_INCOMPLETE`.
- `position` (0-999) orders contacts within the list: `EMERGENCY_DISPATCH` contacts always come
  first, then all others; each group by `position`, then by when the contact was added.

#### `GET /api/v1/property/contacts` (no sign-in)
The contacts of the installation's building (one building per installation),
in the order above; in demo mode too. `404 NOT_FOUND` while the installation has no building.
```json
{ "contacts": [ { "contact_id": "uuid", "kind": "EMERGENCY_DISPATCH", "name": "...", "phone": "112", "details": null, "position": 0 } ] }
```
- An empty list is normal (a new installation). While no contact is `EMERGENCY_DISPATCH`, the
  client shows the chairman a hint to add the emergency dispatch; residents see nothing.
- Who changed a contact and when is stored, but never returned.

#### `POST /api/v1/property/contacts`
(Requires role: `CHAIRMAN`.) Adds a contact; answer `201` with the contact object.
```json
{ "kind": "PLUMBER", "name": "Plumber", "phone": "+372 600 1234", "details": "Weekdays 8-17", "position": 3 }
```
- `phone`, `details` and `position` may be left out. A blank `phone` or `details` is `null`.
  Without `position` the contact goes after the last one (the highest `position` + 1, at most
  999).
- At most **50** contacts per building: one more is `409 CONTACT_LIMIT_REACHED`.

#### `PATCH /api/v1/property/contacts/{contact_id}`
(Requires role: `CHAIRMAN`.) Changes the fields sent; answer `200` with the contact object.
`phone: null` or `details: null` removes it; `kind`, `name` and `position` cannot be `null`.
The rule of a phone or details is checked on the result (`422 CONTACT_INCOMPLETE`). A contact
that does not exist, or one of another building, is `404 CONTACT_NOT_FOUND`.

#### `DELETE /api/v1/property/contacts/{contact_id}`
(Requires role: `CHAIRMAN`.) Answer `204`. Any contact may be deleted, the last emergency
dispatch too. An unknown contact is `404 CONTACT_NOT_FOUND`.

### Apartment cards (epic E8, task P1)
(Requires role: `CHAIRMAN` or `BOARD`.) The board looks after an apartment without seeing who
lives there: residents appear only as their relation to the apartment, never with a user id, name,
e-mail, phone or badge, so a card never depends on a resident's privacy choice. An accountant has no
cards; the meter history is in `GET /api/v1/meters/apartments/{apartment_id}/readings`.

#### `GET /api/v1/property/apartments`
Every object of the caller's building, in the order of objects (section 0, "Objects of several
kinds": apartments, parking spaces, garages; then entrance and the number in natural order).
```json
{
  "apartments": [
    {
      "apartment_id": "uuid", "apartment_number": "2", "apartment_kind": "APARTMENT", "entrance": 1, "floor": 1, "area_m2": "54.30",
      "owner_count": 0, "tenant_count": 1, "resident_count": 0
    }
  ]
}
```
- The counts are the active memberships of active accounts by relation (`OWNER`, `TENANT`,
  `RESIDENT`); pending invitations are not counted. An apartment without anyone has all three at 0.
- `area_m2` is a decimal string with 2 places, as in `GET /property/building`.

#### `GET /api/v1/property/apartments/{apartment_id}`
One card: the fields of the list plus the residents.
```json
{
  "apartment_id": "uuid", "apartment_number": "14", "apartment_kind": "APARTMENT", "entrance": 2, "floor": 4, "area_m2": "54.30",
  "owner_count": 1, "tenant_count": 1, "resident_count": 0,
  "residents": [
    { "relation_type": "OWNER", "since": "2026-10-01T09:00:00Z" },
    { "relation_type": "TENANT", "since": "2026-10-20T15:30:00Z" }
  ]
}
```
- `residents` lists the same memberships the counts count, owners first, then tenants and family,
  each group by `since` (when the membership started; a reopened membership starts again).
- An unknown apartment, or one of another building, is `404 APARTMENT_NOT_FOUND`.

### `PATCH /api/v1/property/memberships/{membership_id}/privacy`
Updates how the user is displayed to neighbors in the micro-forum.
Only the user of that membership may change it. A membership that belongs to someone else returns `404 MEMBERSHIP_NOT_FOUND`, the same as an unknown one, so membership IDs cannot be probed.
**Request:**
```json
{
  "privacy_display_mode": "INITIALS" // "APARTMENT_ONLY" | "INITIALS" | "FULL_NAME"
}
```
**Response 200 OK:**
```json
{
  "membership_id": "uuid",
  "privacy_display_mode": "INITIALS",
  "preview_badge": {
    "display_label": "I. P. (Apt. 14)",
    "role_badge": "OWNER"
  }
}
```

## 2. Meter Readings & Two-Step Anomaly Flow (`meters`)

### Monthly periods and which month a reading belongs to
- **Periods open by themselves.** On the 1st of every month (local time, `INSTANCE_TIMEZONE`) a
  background job opens the period of that month, `OPEN_FOR_RESIDENTS`, with its `due_date` on
  the building's `reading_deadline_day` of the next month (a day past the month's end is its last
  day). Missed months are never filled in afterwards: after a downtime only the current month
  opens. Periods still never move to review or close by themselves (`PATCH …/status`).
- **The month of a resident's reading** (owner decision 2026-11-09). M is the current month, P the
  month before:
  - From the 1st of M until P's `due_date`, a meter that has no reading for P yet (an estimate
    does not count) and no reading in a later period submits **for P**, while P is still
    `OPEN_FOR_RESIDENTS`. That reading is **final** for the resident: the meter's next
    submission goes to M, and P can no longer change (`LATER_READING_EXISTS` once M has one).
  - Otherwise the reading is **for M**, and the resident changes it freely until M ends.
  - Example: submitted on 15 October, the reading is October's and can be changed until
    31 October; on 2 November the next one is November's. Nothing submitted in October and
    submitting on 3 November: the reading is October's, and every later one is November's.
  - Each dashboard meter says where its next submission goes (`next_submission`); a resident
    sending another period gets `409 WRONG_PERIOD` with `target_period_code`.
- The chairman and the accountant correct any period from the matrix as before, and always as
  the board (`ADMIN_OVERRIDE`), their own apartment's meters too (`POST /meters/readings`).
- **Automatic meters** (epic E4, not built yet; owner's rule): the first reading sent in a new
  month closes the previous month, later ones go to the current month. Its exact form (by the
  time of measurement) is settled with E4.

### `GET /api/v1/meters/my-dashboard?period_code=2026-10`
Returns the resident's apartment meters, previous readings, current period status, and deadline.
`period_code` is optional. Without it the dashboard shows P while the user still has a meter
whose next submission goes to P, else M; if that period does not exist (the job has not run
yet), the latest period that is `OPEN_FOR_RESIDENTS`, else the latest period overall. `period` is
`null` when the building has no periods yet. Only active meters of the user's own apartments are
listed. For a `period_code` before a member's first period of an object (the month before their
membership started, epic E16), that object's meters come without `reading`, `previous_value`,
`average_delta` and `previous_delta`; the staff see every period.
```json
{
  "period": { "period_code": "2026-10", "status": "OPEN_FOR_RESIDENTS", "due_date": "2026-11-04T21:59:59Z" },
  "apartments": [
    {
      "apartment_id": "uuid", "apartment_number": "14", "can_submit_readings": true,
      "meters": [
        {
          "meter_id": "uuid", "resource_type": "COLD_WATER", "serial_number": "SN-1", "location_label": "Bathroom",
          "unit": "m3", "previous_value": "124.000", "average_delta": "4.200", "previous_delta": "3.900",
          "reading": { "reading_id": "uuid", "value": "128.200", "consumption_delta": "4.200", "source": "RESIDENT", "is_anomaly_confirmed": false },
          "next_submission": {
            "period_code": "2026-11", "due_date": "2026-12-04T21:59:59Z", "final": false,
            "previous_value": "128.200", "average_delta": "4.100", "reading": null
          }
        }
      ]
    }
  ]
}
```
`reading` is `null` until something was submitted for that period.

**A meter without a start** (epic E13, task R3b): `needs_start` is `true`, in the meter and in its
`next_submission`, while the meter has no initial value and no reading before that period; its
`previous_value` is `null` until the meter's first reading exists (then it is that reading's
`previous_value`, which the first reading may still correct). Every other meter has
`needs_start: false`. Its form asks for the current reading and, optionally, the reading of the
last bill (`POST /meters/readings`, "A meter without a start"). `serial_number` is `null` for a
meter whose serial number is not set yet.

`next_submission`: where this meter's next reading goes (see "Which month a reading belongs
to") and what its form needs. It does not depend on the `period_code` asked for, and its period
can differ from `period` (one meter still due for last month, another already for this one), so
the form uses these fields, not the meter's own:
- `period_code` and `due_date` of that period;
- `final: true` when it is a late reading for the previous month that the resident cannot change
  afterwards (warn before sending: "this is October's reading; you cannot change it later, and
  your next one will be November's");
- `previous_value` (the floor of the new value, except with `needs_start: true`: then it is
  `null` before that period's first reading and that reading's own previous value after it, and a
  correction may go below it), `average_delta` (the anomaly check's average) and `reading` (what
  was already submitted for that period, or `null`), all for that period.

`null` when nothing can be submitted now: the user cannot submit for the apartment
(`can_submit_readings` is `false`), or the target period does not exist yet or is not
`OPEN_FOR_RESIDENTS`.

Consumption hints, so the client can show "your usual consumption is about 4.2 m³" before anything is submitted:
- `average_delta`: the meter's 3-period average before this period, exactly the value the anomaly check uses (docs/ROADMAP_MVP.md, section C: only `RESIDENT`, `ADMIN_OVERRIDE` and `IOT_WEBHOOK` readings that are not confirmed anomalies count). `null` when there is no such history.
- `previous_delta`: the consumption of the latest earlier period that has a reading for the meter (any source). `null` when there is none.
- Both are `null` when `period` is `null`. There is no comparison with the rest of the building: other apartments' consumption is not shown to residents.
- For a member both count only the periods they see (epic E16: from the month before their membership started), also `next_submission.average_delta`; earlier consumption was someone else's. The anomaly check itself still uses the meter's whole history, so a member's `average_delta` can differ from the one the check used. The staff get the full values.

### `GET /api/v1/meters/periods`
The reading periods of the user's building, newest first, for a period selector and the archive of exports. Any user of the building.
```json
{
  "periods": [
    { "period_code": "2026-10", "status": "OPEN_FOR_RESIDENTS", "due_date": "2026-11-04T21:59:59Z" },
    { "period_code": "2026-09", "status": "LOCKED", "due_date": "2026-10-04T20:59:59Z" }
  ]
}
```
An empty list when the building has no periods yet. Matrix and export stay limited to the staff roles.

### `POST /api/v1/meters/readings`
Submits or updates a meter reading for an open period.
Who may submit, and in which period status:

| Caller | Meter | Allowed period status | Stored `source` |
| :--- | :--- | :--- | :--- |
| Member of the meter's apartment with `can_submit_readings` (not the chairman or the accountant) | apartment meter, only for the meter's target period (otherwise `409 WRONG_PERIOD` with `target_period_code`) | `OPEN_FOR_RESIDENTS` (otherwise `409 PERIOD_CLOSED`: the target period itself was moved to review) | `RESIDENT` |
| `CHAIRMAN` / `ACCOUNTANT` | any meter of the building, including master meters and their own apartment's | `OPEN_FOR_RESIDENTS`, `REVIEW_BY_BOARD` (otherwise `409 PERIOD_LOCKED`) | `ADMIN_OVERRIDE` |

- **Reason.** A board change (`ADMIN_OVERRIDE`) to a reading that already exists requires a non-blank `reason` (`422 REASON_REQUIRED`). Blank reasons count as missing.
- **Visibility.** An unknown meter, or one the caller may not see, returns `404 METER_NOT_FOUND`. `BOARD` members see meters in the matrix but get `403 FORBIDDEN` on submit. So does a member without `can_submit_readings`. An unknown period returns `404 PERIOD_NOT_FOUND`.
- **The month.** A resident submits only for the period the rule above gives (`next_submission`);
  any other one is `409 WRONG_PERIOD` with `target_period_code` (a target period that does not
  exist yet is `404 PERIOD_NOT_FOUND`, as before). Re-sending the resident's own reading
  unchanged (a double click, a retry after a timeout) answers `200` with it even when the target
  has moved on meanwhile, as long as its period is still open. The chairman and the accountant
  are not limited and always write as the board (`ADMIN_OVERRIDE`), also for their own apartment
  in its target period (owner decision 2026-12-11): a change of an existing reading needs a
  `reason`, and a co-resident cannot overwrite it.
- **Board corrections stay.** A resident cannot overwrite a reading the board set (`409 READING_SET_BY_BOARD`), even after the period is reopened. Replacing an `AUTO_ESTIMATED` reading is allowed.
- **No rewriting history.** A reading cannot change once a later period already has a reading for that meter (`409 LATER_READING_EXISTS`), because that period's `previous_value` snapshot would silently break.
- **A bounded number of changes.** A resident changes one reading at most 10 times in 24 hours (`READING_CHANGES_PER_METER_PER_DAY`, section 0 "All limits"); the first entry is no change, and each person of the apartment has their own 10: each change is a row of its history that is never deleted. The next one is `429 RATE_LIMITED` with `reason: READING_CHANGES` and `retry_after_seconds`. Sending the same value again changes nothing and is never refused; a board change is never limited.
- **Replaced meters.** An inactive (replaced) meter only accepts board corrections of a reading it already has in that period.
- **No-op.** Re-submitting exactly what is stored is a no-op: no audit row, no event. "Exactly" means the same value, previous value, delta, source, anomaly flag and submitter, and no new `reason`. Otherwise the full path runs, e.g. the board confirming an estimate with the same value.
- `previous_value` is the meter's reading in the latest earlier period, or `initial_value` if there is none; when the meter has neither, see "A meter without a start".
- **A meter without a start** (epic E13, task R3b; docs/epics/E13_ROLLOUT.md section 6a): a meter
  whose `initial_value` is `NULL` and that has no reading in an earlier period.
  - The request may carry `previous_value`, the reading of the association's last bill, at least
    0 and at most `value` (else `422 READING_BELOW_PREVIOUS`). The consumption is then
    `value - previous_value`, the anomaly check runs as usual, and the reading's
    `previous_origin` is `SUBMITTED`.
  - Without `previous_value`, the reading starts the meter: `previous_value` is `value`, the
    consumption is `0.000`, no anomaly check runs, and `previous_origin` is `START`.
  - The same holds for a correction of that first reading, by its resident or by the board, while
    the meter still has no earlier reading. A correction may add or change `previous_value`; one
    that leaves it out keeps the bill's reading given before (owner, 2026-11-21: fixing a typo in
    the value must not erase it), and only an explicit `"previous_value": null` drops it, making
    the reading the meter's start.
  - `previous_value` on any other meter is `422 PREVIOUS_VALUE_NOT_ALLOWED`.
- **`previous_value` of a reading** is in every reading summary (`reading` of the dashboard and
  the matrix), so a correction form can show the bill's reading it keeps.
- **`previous_origin`** of a reading, in every reading payload: `HISTORY` (the reading of an
  earlier period), `INITIAL` (the meter's initial value), `SUBMITTED` (given with the reading, see
  above) or `START` (the reading started the meter). A `START` reading is never counted in
  `average_delta` or `previous_delta`, and shows no consumption (`GET
  /meters/apartments/{apartment_id}/consumption`).
- `average_delta` follows docs/ROADMAP_MVP.md, section C.
- **Locking.** The period is taken `FOR SHARE`, then the meter `FOR UPDATE`. Status changes and estimates lock the period `FOR NO KEY UPDATE` first, then the meters. This one order means a submission and a status change or estimate run one after the other and never deadlock, and a reading can never land in a period that was just closed.
- `due_date` is the end of the local deadline day in `INSTANCE_TIMEZONE` (default `Europe/Tallinn`), sent in UTC: `2026-11-04T21:59:59Z` is 23:59:59 on 4 November in Tallinn. Periods are opened by the monthly job and closed by `PATCH …/status`, never automatically; `due_date` drives the reading reminders (section 6) and ends the time a late reading for the previous month is accepted.

**Request:**
```json
{
  "meter_id": "uuid",
  "period_code": "2026-10",
  "value": "1254.000",
  "previous_value": null,
  "confirmation_level": 0,
  "reason": null
}
```
**Response scenarios:**

`422 Unprocessable Entity` (value lower than the previous reading):
```json
{
  "error_code": "READING_BELOW_PREVIOUS",
  "previous_value": "124.000",
  "submitted_value": "120.000",
  "message": "New reading cannot be lower than previous reading (124.000)."
}
```
`409 Conflict`, popup #1 (`confirmation_level == 0` and delta > threshold). The check uses the meter's whole history; a member is shown in `average_delta` only the average of the periods they see (epic E16), `null` when there is none:
```json
{
  "error_code": "ANOMALY_CONFIRMATION_STEP_1",
  "required_confirmation_level": 1,
  "consumption_delta": "1130.000",
  "average_delta": "4.200",
  "max_reasonable_delta": "25.000",
  "message": "Value is unusually high (consumption 1130.000 m3), are you sure?"
}
```
`409 Conflict`, popup #2 (`confirmation_level == 1` and delta > threshold):
```json
{
  "error_code": "ANOMALY_CONFIRMATION_STEP_2",
  "required_confirmation_level": 2,
  "consumption_delta": "1130.000",
  "message": "Please double-check the digits; this goes directly to billing!"
}
```
`200 OK` (normal delta, or `confirmation_level >= 2`): saves the reading, appends a row to `meters_reading_logs`, and emits `MeterReadingSubmitted` once the request has committed.
```json
{
  "reading_id": "uuid",
  "meter_id": "uuid",
  "period_code": "2026-10",
  "value": "1254.000",
  "consumption_delta": "1130.000",
  "source": "RESIDENT",
  "is_anomaly_confirmed": true
}
```

## 3. Chairman / Accountant Matrix & Controls (`meters`)

### `GET /api/v1/meters/periods/{period_code}/matrix`
(Requires role: `CHAIRMAN`, `BOARD` or `ACCOUNTANT`)

Returns the Building Master Meters summary (`master_total_m3` vs `apartments_sum_m3` and `unallocated_loss_m3`) and the list of all objects with meters and their submission status (`SUBMITTED`, `MISSING`, `AUTO_ESTIMATED`, `ANOMALY_CONFIRMED`).

Optional `?kind=APARTMENT|PARKING|GARAGE` (epic E14) lists the objects of that kind only (an empty list for a kind the building lacks); the balances and the master meters stay those of the whole building, since the master meter measures every object. Errors: `403 FORBIDDEN`, `404 PERIOD_NOT_FOUND`, `422 VALIDATION_ERROR` (a period code of the wrong form, an unknown kind).
```json
{
  "period": { "period_code": "2026-10", "status": "REVIEW_BY_BOARD", "due_date": "2026-11-04T21:59:59Z" },
  "balances": [
    { "resource_type": "COLD_WATER", "unit": "m3", "master_total": "52.000", "apartments_sum": "48.500", "unallocated_loss": "3.500", "starting_meters": 0 }
  ],
  "master_meters": [
    { "meter_id": "uuid", "resource_type": "COLD_WATER", "location_label": "Basement Master", "unit": "m3",
      "previous_value": "1030.000", "needs_start": false, "status": "SUBMITTED",
      "reading": { "reading_id": "uuid", "value": "1082.000", "consumption_delta": "52.000", "source": "ADMIN_OVERRIDE", "is_anomaly_confirmed": false } }
  ],
  "apartments": [
    {
      "apartment_id": "uuid", "apartment_number": "14", "apartment_kind": "APARTMENT", "entrance": 2, "floor": 4, "status": "ANOMALY_CONFIRMED",
      "meters": [
        { "meter_id": "uuid", "resource_type": "COLD_WATER", "location_label": "Bathroom", "unit": "m3",
          "previous_value": "124.000", "needs_start": false, "status": "ANOMALY_CONFIRMED",
          "reading": { "reading_id": "uuid", "value": "1254.000", "consumption_delta": "1130.000", "source": "RESIDENT", "is_anomaly_confirmed": true } }
      ]
    }
  ]
}
```
- `master_meters` lists the Building Master Meters with their ids, so the board can submit them.
- `balances` has one row per resource type and unit that has master meters (kWh and MWh are never summed together), so the generic names also cover kWh and MWh: `master_total_m3` is `master_total` with `unit` `m3`.
- `master_total` is `null` while any master meter of that type has no reading; then `unallocated_loss` is `null` too.
- `unallocated_loss = master_total - apartments_sum` can be negative, which points to a wrong reading.
- A building meter without a start (section 2) has `needs_start: true` in `master_meters` and
  `previous_value: null` until its first reading. While a master meter of the kind has a `START`
  reading in the period, `master_total` and `unallocated_loss` are `null`: its consumption is not
  known yet.
- `starting_meters`: how many apartment meters of that type have a `START` reading in the period
  (section 2, "A meter without a start"); they count as `0.000` in `apartments_sum`, so a number
  above 0 means the balance of that month is incomplete.
- Every `reading` carries `previous_origin` (section 2), so the board sees a start given by a
  resident (`SUBMITTED`) and can check it against the last bill.
- Every meter of the matrix, apartment meters and master meters alike, has `previous_value` (the
  floor of a new value, as in the dashboard) and `needs_start` (section 2, "A meter without a
  start"), so the board's entry form for an apartment without residents offers the reading of
  the last bill exactly where the meter needs a start.
- A meter's status is `MISSING` without a reading; otherwise `ANOMALY_CONFIRMED`, `AUTO_ESTIMATED` or `SUBMITTED`.
- An apartment's status is the most urgent of its meters' statuses, in the order `MISSING` > `ANOMALY_CONFIRMED` > `AUTO_ESTIMATED` > `SUBMITTED`.
- Apartments without active meters are not listed. The payload contains no names.

### `POST /api/v1/meters/periods/{period_code}/estimate-missing`
(Requires role: `CHAIRMAN` or `ACCOUNTANT`)

Finds all active apartment meters without a reading in period_code, calculates their 3-month rolling average delta, inserts readings with source = "AUTO_ESTIMATED", and writes audit logs.
- A meter that already has a reading in a later period is skipped: that later reading's
  consumption already covers this month (its `previous_value` is the reading before this period).
- Allowed only in `REVIEW_BY_BOARD` (`409 PERIOD_NOT_IN_REVIEW`), so residents can no longer submit.
- The estimated `value` is `previous_value + average`, where the average defaults to `0.000` without history. The reading has `submitted_by_user_id = NULL`; its audit row records the triggering user and the reason `"3-month avg estimate"`.
- Running it again estimates nothing new.
- A meter without a start (section 2) cannot be estimated: it is skipped and listed in
  `skipped_without_start` (meter ids) of the response.
- If `previous + average` would exceed NUMERIC(12, 3), nothing is saved and the response is `422 ESTIMATE_OUT_OF_RANGE` with that `meter_id`; enter that reading by hand.
- Response: `{"period_code": "2026-10", "estimated_count": 2, "estimated": [{"reading_id", "meter_id", "apartment_id", "value", "consumption_delta"}], "skipped_without_start": []}`.

### `PATCH /api/v1/meters/periods/{period_code}/status`
Transitions period status (OPEN_FOR_RESIDENTS ↔ REVIEW_BY_BOARD ↔ LOCKED).
- Requires role `CHAIRMAN` or `ACCOUNTANT`.
- Request: `{"status": "REVIEW_BY_BOARD"}`. Response: `{"period_code": "2026-10", "previous_status": "OPEN_FOR_RESIDENTS", "status": "REVIEW_BY_BOARD"}`.
- Allowed transitions:
  - `OPEN_FOR_RESIDENTS → REVIEW_BY_BOARD`
  - `REVIEW_BY_BOARD → OPEN_FOR_RESIDENTS | LOCKED`
  - `LOCKED → REVIEW_BY_BOARD` (reopen before invoices are sent)
- Anything else, including skipping a step or "changing" to the same status, returns `409 INVALID_PERIOD_TRANSITION` with `allowed_statuses`.
- A transition emits `ReadingPeriodStatusChanged`.
- Reopening a period for residents (`REVIEW_BY_BOARD → OPEN_FOR_RESIDENTS`) lets them submit only
  where it is their target (section 2): the current month, or the previous month until its
  `due_date` for meters without a reading for it. Later, readings of an older month are entered
  by the chairman or the accountant.

### `GET /api/v1/meters/readings/{reading_id}/history`
Returns chronological audit trail from meters_reading_logs.
- Visible to `CHAIRMAN`, `BOARD` and `ACCOUNTANT`, and to members of the meter's apartment for a reading of a period they may see (see "Which periods a member sees" below). Anyone else gets `404 READING_NOT_FOUND`.
- The actor is shown only as a masked author badge (`null` for the system), never as a name or user id.
- In pages, oldest first: `limit` (1 to 200, default 50) and `offset` (default 0); `total` is the number of all changes of the reading (backend task 018).
- Response: `{"reading_id", "meter_id", "period_code", "entries": [{"changed_at", "old_value", "new_value", "source", "reason", "changed_by": {"display_label", "role_badge"} | null}], "total"}`.

### `GET /api/v1/meters/apartments/{apartment_id}/readings`
The reading history of one apartment across periods (epic E8, task P1): the apartment card of the
board, and later the resident's consumption chart.
- Visible to `CHAIRMAN`, `BOARD` and `ACCOUNTANT` for every apartment of the building, and to the
  active members of that apartment. Anyone else, and an unknown apartment, gets
  `404 APARTMENT_NOT_FOUND`.
- **Which periods a member sees** (epic E16, decision 9; it ends E8's "the history belongs to the
  apartment"): an owner, tenant or resident sees the periods from the month before the month
  their membership started (`since`, in the installation's time zone: the handover reading)
  onward; earlier readings belonged to someone else. `CHAIRMAN`, `BOARD` and `ACCOUNTANT` see
  every period, also for an object they live in. A returning member sees from their new start.
- `periods` are the building's latest 24 periods the caller may see, newest first, with or
  without readings.
- `meters` are the apartment's active meters, plus replaced meters that have a reading in those
  periods (`is_active: false`), by resource type and location.
- Each meter's `readings` are newest first and only for periods that have one; a period without a
  reading for a meter is simply missing from its list. `source: "AUTO_ESTIMATED"` marks an
  estimate, so a chart can show it differently.
- No names: who submitted a reading is in `GET /meters/readings/{reading_id}/history`.
```json
{
  "apartment_id": "uuid",
  "apartment_number": "14",
  "periods": [
    { "period_code": "2026-10", "status": "OPEN_FOR_RESIDENTS", "due_date": "2026-11-04T21:59:59Z" },
    { "period_code": "2026-09", "status": "LOCKED", "due_date": "2026-10-04T20:59:59Z" }
  ],
  "meters": [
    {
      "meter_id": "uuid", "resource_type": "COLD_WATER", "serial_number": "SN-1", "location_label": "Bathroom",
      "unit": "m3", "is_active": true,
      "readings": [
        { "period_code": "2026-09", "reading_id": "uuid", "value": "115.000", "consumption_delta": "6.000", "source": "RESIDENT", "is_anomaly_confirmed": false }
      ]
    }
  ]
}
```

### `GET /api/v1/meters/apartments/{apartment_id}/consumption?months=12`
One apartment's consumption per month, ready for a chart (the resident's 12-month chart and the
board's apartment card).
- Visible to the same people as `GET /meters/apartments/{apartment_id}/readings`: `CHAIRMAN`,
  `BOARD` and `ACCOUNTANT` for every apartment of the building, and the active members of that
  apartment, with the same periods (a member: from the month before their membership started).
  Anyone else, and an unknown apartment, gets `404 APARTMENT_NOT_FOUND`.
- `months`: how many of the building's latest periods, 1 to 24, default 12. Anything else is
  `422 VALIDATION_ERROR`.
- `periods` are those periods **oldest first** (chart order), with their status, so a chart can
  mark the month that is still open. A building with fewer periods returns fewer, and so does a
  member for the months before the one before their membership started.
- `resources` has one series per resource type and unit of the apartment's meters (active ones,
  plus replaced ones with a reading in those periods), alphabetically by `resource_type`, then
  `unit`; pick a chart colour by `resource_type`, not by position. Each series has one entry per
  period, in the same order as `periods`:
  - `consumption`: the sum of `consumption_delta` of the apartment's meters of that type in that
    period, a decimal string with 3 decimals; a meter replaced during the period counts with both
    its readings. It can be negative after a correction. `null` when no meter of that type has a
    reading in that period (not submitted yet, or the meter did not exist): show a gap, not 0.
    A `START` reading (section 2, "A meter without a start") has no consumption: it counts as
    having no reading here.
    With two meters of a type (kitchen and bathroom), an open month can show only the one
    already submitted.
  - `estimated`: `true` when at least one of those readings is an estimate (`AUTO_ESTIMATED`).
- No building averages and no other apartments: a resident only sees their own apartment.
```json
{
  "apartment_id": "uuid",
  "apartment_number": "14",
  "periods": [
    { "period_code": "2026-09", "status": "LOCKED", "due_date": "2026-10-04T20:59:59Z" },
    { "period_code": "2026-10", "status": "OPEN_FOR_RESIDENTS", "due_date": "2026-11-04T21:59:59Z" }
  ],
  "resources": [
    {
      "resource_type": "COLD_WATER", "unit": "m3",
      "months": [
        { "period_code": "2026-09", "consumption": "6.000", "estimated": false },
        { "period_code": "2026-10", "consumption": null, "estimated": false }
      ]
    }
  ]
}
```

### `GET /api/v1/meters/consumption?months=12`
The building's consumption per month and the average per apartment and per m², for the board
(compare the months, spot a leak or a meter that stopped).
- Requires role `CHAIRMAN`, `BOARD` or `ACCOUNTANT` (`403 FORBIDDEN` for anyone else). Residents
  never get building averages.
- `months` and `periods` as above (1 to 24, default 12, oldest first).
- `resources` has one series per resource type and unit of the building's apartment meters,
  ordered as above.
  Master meters (the basement) are left out: they measure the same water again; compare them in
  the matrix (`master_meters`, `unallocated_loss`). Each entry, one per period:
  - `total`: the sum of `consumption_delta` of all apartment meters of that type in the period
    (3 decimals); `null` when no apartment has a reading (a gap, as above).
  - `apartments_counted`: apartments with at least one reading of that type in the period (an
    apartment counts once, with its whole area, even if only one of its meters has a reading).
  - `average_per_apartment`: `total / apartments_counted`, 3 decimals, rounded half up; `null`
    when no apartment has a reading.
  - `average_per_m2`: the consumption of the counted objects that have an area, divided by
    their summed area, 4 decimals, rounded half up; `null` when no object has a reading or the
    counted objects have no recorded area (a garage meter without an area does not inflate it).
  - `apartments_counted` and `average_per_apartment` mean objects of any kind with this meter
    (an electricity meter of a garage counts).
  - `estimated_readings`: how many of those readings are estimates (`AUTO_ESTIMATED`).
  An apartment without a reading is not counted as 0, so a month that is still open shows the
  total and the average of the apartments that have submitted so far.
- No apartment numbers and no names: only totals and averages.
```json
{
  "periods": [
    { "period_code": "2026-10", "status": "LOCKED", "due_date": "2026-11-04T21:59:59Z" }
  ],
  "resources": [
    {
      "resource_type": "COLD_WATER", "unit": "m3",
      "months": [
        {
          "period_code": "2026-10", "total": "312.000", "apartments_counted": 58,
          "average_per_apartment": "5.379", "average_per_m2": "0.0951", "estimated_readings": 3
        }
      ]
    }
  ]
}
```

### `GET /api/v1/meters/periods/{period_code}/export-csv`
Executes plugins/common/csv_export and streams a CSV file of the period's readings.
- Requires role `CHAIRMAN`, `BOARD` or `ACCOUNTANT`. Served as `text/csv; charset=utf-8` with `Content-Disposition: attachment; filename="readings-2026-10.csv"`.
- Columns: `period_code, entrance, apartment_number, meter_id, resource_type, serial_number, location_label, unit, previous_value, value, consumption_delta, source, is_anomaly_confirmed, recorded_at, previous_origin, apartment_kind` (`serial_number` empty when it is not set; `previous_origin` as in section 2). `apartment_kind` (epic E14) is the last column, so existing imports of the accountant keep working: `APARTMENT`, `PARKING` or `GARAGE`, empty for a master meter. A parking space or a garage has an empty `entrance` too: the master meter is the row with `MASTER` in `apartment_number`.
- Master meters have an empty apartment, and `MASTER` in `apartment_number`.
- Text cells that would start a spreadsheet formula are prefixed with `'` (CSV-injection guard). That covers `= + - @`, also after leading whitespace or line breaks and in full-width forms (NFKC), and a leading tab, CR or LF. No names.
- If the CSV plugin is not enabled (`ENABLED_PLUGINS`), the response is `404 EXPORTER_NOT_ENABLED`.

## 4. Emergency Alerts & Community Forum (`communication`)

### Who sees which post
- Every post belongs to one building. Users of another building never see it: `404 POST_NOT_FOUND`.
- **Targeting** (`target_scope`, epic E14): the rule is per object, so a person is reached through each of their objects that the target holds, and only through those (section 0, "Objects of several kinds"):
  - `ALL_BUILDING` ("the whole building"): every apartment (objects of kind `APARTMENT`); an owner or a tenant of a parking space or a garage without an apartment is not reached;
  - `ALL_OBJECTS` ("everything"): every object of every kind;
  - `KINDS`: every object of the kinds in `target_kinds` (`APARTMENT`, `PARKING`, `GARAGE`);
  - `ENTRANCE`: the apartments of `target_entrance` (other kinds have no entrance);
  - `APARTMENT_LIST`: the objects in `target_apartment_ids`, of any kind.
  A user with several objects sees the posts targeted at any of them.
- `CHAIRMAN` and `BOARD` see every post of the building, including alerts targeted elsewhere (they publish and resolve them). An `ACCOUNTANT` sees, by the role, the posts to `ALL_BUILDING`, `ALL_OBJECTS` and to `KINDS` that include `APARTMENT`, and on top what targets their own objects. A `USER` sees only what targets their objects.
- **Each post type has one visibility rule**, used by the feed, the post, its comments and the acknowledgement:
  - `EMERGENCY`, `OFFICIAL_NOTICE`: the target, as above;
  - `FORUM_TOPIC`: its target, as above (`ALL_BUILDING`, `ALL_OBJECTS` or `KINDS`);
  - `BOARD_TOPIC` (the board's micro-forum, epic E8): the chairman and the board only, never the accountant or residents; whoever leaves the board loses access at once;
  - `APARTMENT_THREAD`: the chairman and the board see every thread. A member of the thread's apartment sees the threads started no earlier than their membership (`since <= created_at`, see `GET /property/me`), so a new tenant does not read the previous tenant's conversations. A member who wrote in a thread from that apartment (started it or commented) keeps seeing it with any active membership in that apartment; writing as the board does not count. Nobody else: not former members, not other residents, not an accountant who is not a member.
- A post that exists but is not visible to you returns the same `404 POST_NOT_FOUND` as an unknown one, so ids cannot be probed.
- A forum topic goes to the whole building, to everything or to kinds (epic E14 K3: a topic about the garage gate for the garages); a board topic is always `ALL_BUILDING`. Entrances and lists are for `EMERGENCY` and `OFFICIAL_NOTICE`; a thread targets exactly one object.

### Who may publish
| `post_type` | Who | Badge context when `author_apartment_id` is omitted |
| :--- | :--- | :--- |
| `EMERGENCY` | `CHAIRMAN`, `BOARD` | none: the board speaks as the board (`Chairman` / `Board`) |
| `OFFICIAL_NOTICE` | `CHAIRMAN`, `BOARD` | none |
| `FORUM_TOPIC` | the board to any of its targets; anyone else to the whole building only with an active membership of an apartment, and to kinds only of which they hold an active membership (an owner of a garage writes to the garages); everything (`ALL_OBJECTS`) is for the board | the author's first object inside the target, in the order of objects; none for a board member without one there |
| `APARTMENT_THREAD` | `CHAIRMAN`, `BOARD` to any apartment; anyone else to an apartment they are a member of | decided by the server (see "Board <-> apartment threads") |
| `BOARD_TOPIC` | `CHAIRMAN`, `BOARD` | none, and none may be given: the author is shown by name (see "The board's micro-forum") |

Anyone else gets `403 FORBIDDEN`, before any check of the target (`422`), so a resident learns nothing about objects they do not hold. `ALL_OBJECTS` and `KINDS` are for the board (emergencies and notices). Comments use the commenter's first object inside the post's target unless `author_apartment_id` says otherwise; in a thread the server decides.

**The badge stays inside the target** (privacy, epic E14): an `author_apartment_id` of a post or a comment must be one of the author's objects inside the post's target, else `422 INVALID_AUTHOR_APARTMENT` (a comment signed `Apt. 14` under a notice for the garages would tell everyone that Apt. 14 holds a garage). This also applies to `ENTRANCE` and `APARTMENT_LIST` posts, where an object outside the target was accepted before. A thread and a board topic keep their own rules.

### Author badges
- Authors are resolved on every read through `AuthorBadgeService.get_masked_author_badges` (one batched call per page), following the badge rules in section 0. So a later change of the privacy mode also changes the badge of old posts.
- `author_apartment_id` (optional on posts and comments) must be one of the caller's own apartments, else `422 INVALID_AUTHOR_APARTMENT`. It only chooses which membership's privacy mode applies.
- Payloads never contain an author's user id, email or phone, and a name only as the badge allows it. The one exception is the board's micro-forum: there `display_label` is the author's full name (see "The board's micro-forum"). `is_mine` tells the caller which posts and comments are their own. The frontend renders a badge as `"<display_label> • <role_badge>"`, e.g. `"Apt. 14 • OWNER"`.

### Free text
`title` (1..255 characters), post `body` (1..10000) and comment `body` (1..4000) use the safe-text types: they are trimmed first, then must not be blank and must fit the limit, and they reject control characters such as NUL (`422 VALIDATION_ERROR`). Tab, LF and CR are allowed.

### Post object (`PostView`)
```json
{
  "id": "uuid",
  "post_type": "FORUM_TOPIC",
  "category": "GENERAL",
  "title": "Let's install a bike rack in the yard",
  "body": "Neighbours, what do you think?",
  "author_badge": { "display_label": "Apt. 14", "role_badge": "OWNER" },
  "is_mine": false,
  "target_scope": "ALL_BUILDING",
  "target_entrance": null,
  "target_apartment_ids": null,
  "target_kinds": null,
  "is_active": true,
  "comments_enabled": true,
  "comments_count": 3,
  "created_at": "2026-10-25T10:00:00Z",
  "last_activity_at": "2026-10-26T18:30:00Z",
  "origin": null,
  "edited_at": null,
  "hidden_at": null,
  "hidden_reason": null
}
```
- `post_type`: `EMERGENCY` | `OFFICIAL_NOTICE` | `FORUM_TOPIC` | `APARTMENT_THREAD` | `BOARD_TOPIC`.
- `origin`: `null` for a post a person wrote; `MAINTENANCE` for one the maintenance calendar
  published (section 11, task M2): a board topic reminding of a task, or an official notice of
  a task. Its author is the board member it was published for (the badge as usual); show it as
  "automatic reminder from the maintenance calendar". `category`: `GENERAL` | `WATER_SHUTOFF` | `MAINTENANCE` | `MARKETPLACE`.
- `is_active` is `false` only for a resolved emergency; every other post is always active.
- `last_activity_at`: the time of the newest comment, or `created_at` while there is none.
- `edited_at`: when the author last changed the title or body, `null` if never (see "Editing your
  own posts and comments"). Show "edited".
- `hidden_at`, `hidden_reason`: set while the board has hidden the topic (see "Hiding by the
  board"); only its author and the board ever get a hidden topic. `null` otherwise.

### Board <-> apartment threads (`APARTMENT_THREAD`, epic E8)
A private conversation between the board and one apartment (docs/epics/E8_APARTMENT_PROFILES.md section 3). It is created with `POST /posts` and answered with `POST /posts/{id}/comments`; the title is the subject.
- **Target:** `"target_scope": "APARTMENT_LIST"` with exactly one id in `target_apartment_ids` (`422 INVALID_TARGET` otherwise; an apartment of another building is listed in `unknown_apartment_ids`).
- **Who starts one:** the chairman and the board write to any apartment of the building. Anyone else writes to the board only from an apartment they are a member of; another apartment is `403 FORBIDDEN`.
- **Who writes as whom** (posts and comments alike): an active member of the thread's apartment writes from that apartment, and the badge follows that membership's privacy mode; anyone else who sees the thread (the board) writes without an apartment and is shown as `Chairman` / `Board`. A board member who lives in the apartment therefore writes as a resident of it (the badge still says `BOARD`, section 0). `author_apartment_id` may be omitted or `null`; any other value must be the thread's apartment and the caller must be its member, else `422 INVALID_AUTHOR_APARTMENT`.
- **An apartment without residents** (no active member with an active account) is `422 APARTMENT_HAS_NO_RESIDENTS`: nobody but the board could ever read the thread.
- **A record:** `comments_enabled` must be `true` (`422 VALIDATION_ERROR`), and threads are never edited or deleted (`409 POST_NOT_DELETABLE`). `category` is free, default `GENERAL`.
- **Not in the forum feed:** see the inbox in `GET /posts` below.
- Every new thread and every reply emits `ApartmentMessagePosted` (see "Domain events"); the notifications are in section 6.

### The board's micro-forum (`BOARD_TOPIC`, epic E8)
Topics only the chairman and the board see: handover notes, where the keys are, contractors, later the reminders of the maintenance calendar (docs/epics/E8_APARTMENT_PROFILES.md section 5).
- **Create:** `POST /posts` with `"post_type": "BOARD_TOPIC"`, a title and a body; `target_scope` stays `ALL_BUILDING` (anything else is `422 INVALID_TARGET`). `category` and `comments_enabled` work as for forum topics. Anyone but the chairman and the board: `403 FORBIDDEN`.
- **Authors by full name:** the post and its comments have `author_badge.display_label` = the author's full name as registered ("Former resident" after the account was closed) and the usual `role_badge`. Board members know each other and act publicly for the association, so this is no disclosure (owner decision); nowhere else is a name shown without the person's privacy choice. `author_apartment_id` must be omitted or `null` on topics and comments, else `422 INVALID_AUTHOR_APARTMENT`.
- **Read and reply:** `GET /posts?post_type=BOARD_TOPIC`, `GET /posts/{id}`, `POST /posts/{id}/comments`. Anyone else gets `404 POST_NOT_FOUND`.
- **Delete:** the chairman and any board member (see `DELETE /posts/{post_id}`).
- **No notifications**, not even in the app (owner decision): new topics and comments create no notification and no domain event.

### `GET /api/v1/communication/emergencies/active`
Active `EMERGENCY` posts that target the caller (see "Who sees which post"), newest first. Each item is a post object plus `acknowledged_at`: when the caller acknowledged it, or `null`. The UI shows the sticky banner for items with `acknowledged_at: null`.

### `POST /api/v1/communication/emergencies/{post_id}/acknowledge`
Records that the caller saw the alert ("Acknowledge" hides the banner for that user only).
- Idempotent: acknowledging again keeps and returns the first time. Works on resolved alerts too.
- Only for an emergency visible to the caller; anything else is `404 POST_NOT_FOUND`.
- Response: `{"post_id": "uuid", "acknowledged_at": "2026-10-25T10:05:00Z"}`.

### `POST /api/v1/communication/emergencies/{post_id}/resolve`
(Requires role: `CHAIRMAN` or `BOARD`)
Ends an emergency: `is_active` becomes `false`, so the banner disappears for everyone. The post stays readable in the feed.
- Idempotent: resolving again returns the same response. Only the call that actually ends it emits `EmergencyAlertResolved`.
- Not an emergency of the caller's building: `404 POST_NOT_FOUND`.
- Response: `{"post_id": "uuid", "is_active": false}`.

### `GET /api/v1/communication/posts?post_type=FORUM_TOPIC&category=GENERAL&limit=50&offset=0`
The feed: posts visible to the caller, newest first (`created_at`, then `id`), as a list of post objects.
- `post_type` and `category` are optional filters; without `post_type` the feed contains every type except `APARTMENT_THREAD` and `BOARD_TOPIC`, including resolved emergencies.
- `post_type=BOARD_TOPIC` is the board's micro-forum, newest activity first (`last_activity_at`, then `id`), like the thread inbox.
- `post_type=APARTMENT_THREAD` is the "Messages" inbox: the caller's threads, newest activity first (`last_activity_at`, then `id`). `apartment_id` narrows it to one apartment's threads (the board opens them from the apartment card); it is accepted only together with `post_type=APARTMENT_THREAD`, else `422 VALIDATION_ERROR`. An apartment the caller cannot see gives an empty list.
- `limit` 1..100 (default 50), `offset` 0..100000 (default 0).

### `POST /api/v1/communication/posts`
Creates a post. Response `201 Created` with the post object.
**Request:**
```json
{
  "post_type": "EMERGENCY",
  "category": "WATER_SHUTOFF",
  "title": "Cold water off until 18:00",
  "body": "A riser in entrance 2 is being replaced.",
  "target_scope": "ENTRANCE",
  "target_entrance": 2,
  "target_apartment_ids": null,
  "target_kinds": null,
  "comments_enabled": true,
  "author_apartment_id": null
}
```
- Defaults: `category` `GENERAL`, `target_scope` `ALL_BUILDING`, `comments_enabled` `true`. Unknown fields are rejected.
- **Target rules** (`422 INVALID_TARGET`, with a `message` that names the problem):
  - `ALL_BUILDING` and `ALL_OBJECTS` take neither `target_entrance` nor `target_apartment_ids` nor `target_kinds`;
  - `ENTRANCE` needs `target_entrance`, and the building must have an apartment in that entrance;
  - `KINDS` needs `target_kinds`, 1..3 different kinds (duplicates are dropped; the list holds at most 6 entries, else `422 VALIDATION_ERROR`), and the building must have an object of every kind named (`unknown_kinds` lists the others); reading or filtering by such a kind simply finds nothing;
  - only `KINDS` takes `target_kinds`;
  - `APARTMENT_LIST` needs 1..500 different apartment ids (duplicates are dropped before counting; the list holds at most 1000 entries, else `422 VALIDATION_ERROR`), all in the caller's building; unknown ones are listed in `unknown_apartment_ids`. An empty list counts as not given;
  - a `FORUM_TOPIC` is `ALL_BUILDING`, `ALL_OBJECTS` or `KINDS` (not an entrance or a list);
  - an `APARTMENT_THREAD` must be `APARTMENT_LIST` with exactly one apartment.
- Creating an `EMERGENCY` emits `EmergencyAlertPublished` after the request commits.
- **At most 60 posts an hour and 300 in 24 hours per author** (`POSTS_PER_HOUR`, `POSTS_PER_DAY`,
  section 0 "All limits"): a ceiling against a flood by one account, far above ordinary use. The
  next one is `429 RATE_LIMITED` with `reason: POST_LIMIT` and `retry_after_seconds`. An
  `EMERGENCY` is never held back, and neither is what the maintenance calendar publishes
  (section 11); neither counts towards the limit.

### `GET /api/v1/communication/posts/{post_id}?comments_limit=200&comments_offset=0`
The post object plus one page of `comments`, oldest first: `[{"id", "post_id", "body", "author_badge", "is_mine", "created_at", "edited_at", "hidden_at", "hidden_reason"}]`. A hidden comment keeps its place; for everyone but its author and the board its `body` and `hidden_reason` are `null` (see "Hiding by the board"). `comments_limit` 1..500 (default 200), `comments_offset` 0..100000; `comments_count` is always the total. A post not visible to the caller is `404 POST_NOT_FOUND`.

### `DELETE /api/v1/communication/posts/{post_id}`
(Requires role: `CHAIRMAN` or `BOARD`)
Moderation: deletes a forum topic or a board topic together with its comments, for everyone; the chairman and any board member may (owner decision 2026-11-13: the board moderates the forum, docs/VISION.md). Response `204 No Content`.
- A soft delete: the row keeps `deleted_at` and `deleted_by_user_id` for disputes, but every read treats the topic as gone (`404 POST_NOT_FOUND`, also for the chairman and for a second delete).
- Only `FORUM_TOPIC` and `BOARD_TOPIC` posts: an emergency, an official notice or a thread returns `409 POST_NOT_DELETABLE` with its `post_type` (an emergency is resolved instead). Anyone else (an accountant, a resident) gets `403 FORBIDDEN`.
- Every deletion emits `PostDeleted` (see "Domain events"), stored in the building's event history.
- A post of another building, or an unknown one, is `404 POST_NOT_FOUND`.

### `POST /api/v1/communication/posts/{post_id}/comments`
Request: `{"body": "Good idea!", "author_apartment_id": null}`. Response `201 Created` with the comment object.
- The post must be visible to the caller (`404 POST_NOT_FOUND`), have `comments_enabled` (`409 COMMENTS_DISABLED`) and not be hidden (`409 POST_HIDDEN`).
- **At most 30 comments a minute and 600 an hour per author**, over all posts (`COMMENTS_PER_MINUTE`, `COMMENTS_PER_HOUR`): the next one is `429 RATE_LIMITED` with `reason: COMMENT_LIMIT` and `retry_after_seconds`.

### Editing your own posts and comments
Authors fix their own words; the edit is visible (`edited_at`), and nobody is notified again.
- `PATCH /api/v1/communication/posts/{post_id}` with `{"title": "...", "body": "..."}` (either or
  both; the free-text rules above; unknown fields are rejected; an empty object is
  `422 VALIDATION_ERROR`). Response `200` with the post object.
  - Only the author, and only `FORUM_TOPIC` and `BOARD_TOPIC`. Someone else's post that you can
    see is `403 FORBIDDEN`.
  - `409 POST_NOT_EDITABLE` (with `post_type`) for an emergency or an official notice (official
    records; the emergency text has already gone out as a message), a thread (a record), a post
    the maintenance calendar published (`origin` set), and a hidden topic.
  - A forum topic is editable for 24 hours after `created_at`; later it is
    `409 EDIT_WINDOW_CLOSED` with `editable_until` (ISO 8601, UTC), so neighbours never find an old post
    rewritten. A board topic has no time limit: its notes ("where the keys are") are kept
    up to date for months (owner decision 2026-11-13).
- `PATCH /api/v1/communication/posts/{post_id}/comments/{comment_id}` with `{"body": "..."}`.
  Response `200` with the comment object.
  - Only the comment's author (`403 FORBIDDEN` otherwise). The post must be visible to you
    (`404 POST_NOT_FOUND`) and the comment must belong to it (`404 COMMENT_NOT_FOUND`).
  - `409 COMMENT_NOT_EDITABLE` for a comment in a thread with the board (a record), any comment
    on a post the maintenance calendar published (`origin` set: it writes its "done", "skipped"
    and "moved" records there as comments), a hidden comment, and any comment on a hidden topic.
  - Every comment is editable for 24 hours after its `created_at`, also in the board's
    micro-forum; later it is `409 EDIT_WINDOW_CLOSED` with `editable_until` (ISO 8601, UTC).
- `edited_at` is set to the time of the edit, and only when the text really changed; sending the
  same text again changes nothing. There is no edit history yet (backlog B-2).
- The checks run in this order: visible (`404`), the author (`403`), editable at all (`409
  POST_NOT_EDITABLE` / `COMMENT_NOT_EDITABLE`), within 24 hours (`409 EDIT_WINDOW_CLOSED`). The
  client shows "Edit" on its own items while `created_at` + 24 h has not passed (for forum
  topics and comments) and treats `EDIT_WINDOW_CLOSED` as "too late" (its clock may differ).

### Hiding by the board (moderation)
The chairman and the board (`CHAIRMAN`, `BOARD`; anyone else `403 FORBIDDEN`) hide a forum topic
or a single comment that breaks the house rules, with a reason. Hidden content is kept, not
deleted, and can be shown again.
- `POST /api/v1/communication/posts/{post_id}/hide` with `{"reason": "..."}` (1..500 characters,
  the free-text rules above). Response `200` with the post object.
  - Only `FORUM_TOPIC`; any other type is `409 POST_NOT_HIDEABLE` with its `post_type` (the
    board's own topics are deleted instead, emergencies resolved).
  - A hidden topic disappears from the feed and its page is `404 POST_NOT_FOUND` for everyone
    except its author and the board. They see it with `hidden_at` and `hidden_reason`. Nobody can
    comment on it (`409 POST_HIDDEN`) or edit it.
- `POST /api/v1/communication/posts/{post_id}/comments/{comment_id}/hide` with
  `{"reason": "..."}`. Response `200` with the comment object.
  - Comments on `FORUM_TOPIC`, `OFFICIAL_NOTICE` and `EMERGENCY` posts; a comment in a thread or
    in the board's micro-forum is `409 COMMENT_NOT_HIDEABLE` with the post's `post_type`.
  - A hidden comment stays in its place as a placeholder, so the conversation still makes sense:
    for everyone but its author and the board, `body` is `null` and `hidden_at` is set
    ("Hidden by the board"). Its author and the board also see the text and `hidden_reason`.
    `comments_count` still counts it.
- `POST .../hide` on something already hidden keeps the first time and reason and returns the
  current object. `POST /api/v1/communication/posts/{post_id}/unhide` and
  `POST /api/v1/communication/posts/{post_id}/comments/{comment_id}/unhide` (no body) show it
  again; on something that is not hidden they change nothing. They follow the same rules as hide:
  the board only, and only the types above (`409 POST_NOT_HIDEABLE` / `COMMENT_NOT_HIDEABLE`).
- Who hid it is not shown: the board acts as the board. The reason is free text: it is never
  logged and never put into an event.
- The chairman and the board can still delete a forum topic (`DELETE /posts/{post_id}`), hidden or
  not.

### Domain events
Published on the event bus **after** the request's transaction commits (never for a rolled-back change). Payloads carry ids, codes and the target only, no titles, bodies or names; a notifier reads the text through `CommunicationService`.
- `EmergencyAlertPublished`: `post_id`, `building_id`, `category`, `target_scope`, `target_entrance`, `target_apartment_ids`, `target_kinds` (empty unless `KINDS`; absent in events stored before epic E14), `published_by_user_id`.
- `EmergencyAlertResolved`: `post_id`, `building_id`, `resolved_by_user_id`.
- `PostDeleted` (E8/P4): a forum topic or a board topic was deleted. `post_id`, `building_id`, `post_type`, `deleted_by_user_id`. Nobody subscribes to it; it is the record of the deletion.
- `PostHidden`, `PostUnhidden` (moderation, #18): a forum topic was hidden or shown again.
  `post_id`, `building_id`, `moderator_user_id`. `CommentHidden`, `CommentUnhidden`: the same for
  a comment, with `comment_id` and `post_id`. No reason (free text) in the payload. Nobody
  subscribes; they are the moderation record in the building's event history. Edits emit no event.
- `OfficialNoticePublished` (E10/M2): every new `OFFICIAL_NOTICE`, written by hand or published
  by the maintenance calendar. `post_id`, `building_id`, `target_scope`, `target_entrance`,
  `target_apartment_ids`, `target_kinds` (as above), `published_by_user_id`; drives `NOTICE_PUBLISHED` (section 6, task M3).
- `ApartmentMessagePosted` (E8/P3): a new `APARTMENT_THREAD` or a comment on one. `post_id`, `comment_id` (`null` for the thread itself), `building_id`, `apartment_id`, `author_user_id`, `from_board` (the author wrote as the board, without an apartment).

Further moderation (authors deleting their own posts and comments, reports by residents, a readable moderation log, edit history, purging deleted content) is in the backlog, docs/BACKLOG.md B-2.

## 5. Demo mode (`demo`)

### `GET /api/v1/demo/users`
The users of the demo role switcher. **No authentication**, because the switcher needs the list before anyone acts as a user. Only while `DEMO_MODE_ENABLED=true`; otherwise `404 NOT_FOUND`, like an unknown route.
```json
[
  { "user_id": "uuid", "label": "Owner Apt 14", "building_role": "USER", "apartment_number": "14", "relation_type": "OWNER",
    "objects": [ { "kind": "APARTMENT", "number": "14", "relation": "OWNER" }, { "kind": "PARKING", "number": "1", "relation": "OWNER" } ] },
  { "user_id": "uuid", "label": "Owner Garage 12", "building_role": "USER", "apartment_number": null, "relation_type": null,
    "objects": [ { "kind": "GARAGE", "number": "12", "relation": "OWNER" } ] }
]
```
- Send `user_id` as `X-Demo-User-Id` to act as that user.
- `objects` (epic E14): what the user holds in the demo building, each with its `kind` (`APARTMENT`, `PARKING`, `GARAGE`), `number` and `relation` (a `RelationType`: `OWNER`, `TENANT`, `RESIDENT`), in the order of objects; empty for the chairman and the accountant. `apartment_number` and `relation_type` name the user's apartment only (kind `APARTMENT`) and are `null` for a user without one, so a client that reads them alone never shows `12` as Apt. 12. These are the objects the demo seeds; the public demo is shared (section "Demo building"), so a membership may have ended since, or never have been added (the completion skips an inactive user).
- Lists only the seeded demo users that exist and are active (an empty list on an instance without demo data). No names, emails or phones.
- The ids are fixed (the same on every instance), but clients should read them from this endpoint.

### Demo building "KÜ Sõpruse 12"
Seeded at startup by `src/app/seed.py` when `SEED_DEMO_DATA=true` (local Docker and the public demo), and only into an **empty** database: an instance that already has another building is never touched, and a restart seeds nothing twice.

**The completion of the demo building** (epic E14, task K6): on every start an existing demo building gets what was added to the demo later (the parking spaces, the garage and their people and posts below), and only what is missing: nothing is duplicated, and nothing the users changed is undone (a deleted topic stays deleted, a resolved emergency resolved, a closed poll closed, an ended membership ended). It skips a step whose demo user is inactive (a closed account) or whose e-mail another account has taken, never changes the electorate of a poll that exists, and never stops the start-up: an error is logged as `seed_demo_completion_failed` and the rest of the demo stays as it was. It never runs on a real installation.

| Label | Role | Apartment | Privacy mode | Shown in the forum as |
| :--- | :--- | :--- | :--- | :--- |
| Chairman | `CHAIRMAN` | none | | `Chairman` (`BOARD`) |
| Board member (Apt 15) | `BOARD` | 15, owner | `FULL_NAME` | `Peeter Saar (Apt. 15)` (`BOARD`) |
| Accountant | `ACCOUNTANT` | none | | `Accountant` (`ACCOUNTANT`) |
| Owner Apt 14 | `USER` | 14, owner | `APARTMENT_ONLY` | `Apt. 14` (`OWNER`) |
| Owner Apt 1 | `USER` | 1, owner | `FULL_NAME` | `Kati Mets (Apt. 1)` (`OWNER`) |
| Tenant Apt 2 | `USER` | 2, tenant | `INITIALS` | `M. T. (Apt. 2)` (`RESIDENT`) |
| Owner Garage 12 | `USER` | garage 12, owner (no apartment) | `INITIALS` | `T. K. (G12)` (`OWNER`) |
| Tenant Parking P-2 | `USER` | parking space P-2, tenant (no apartment) | `APARTMENT_ONLY` | `P-2` (`RESIDENT`) |

The owner of Apt 14 also owns parking space `1` (`APARTMENT_ONLY` on both): one person, two objects and two badges, `Apt. 14` and `P1`, that are not linked.

- **Association:** `KÜ Sõpruse 12`, registry code `80123456`, `Sõpruse pst 12, Kristiine, 10615 Tallinn`. An instance seeded before the registry code existed gets the code and the address on its next start (only the demo building, only while its `registry_code` is empty).
- **Building:** entrance 1 has apartments 1, 2, 3; entrance 2 has 13, 14, 15. Apartments 3 and 13 have no app users. Every apartment has a cold and a hot water meter; the basement has a cold and a hot water master meter. Besides the apartments (epic E14): parking space `1` (`P1`, no floor, no area; the same number as Apt 1 on purpose), parking space `P-2` (floor -1, no area) and garage `12` (`G12`, 18.50 m², no floor), none with an entrance. The parking spaces have no meters; the garage has an electricity meter (kWh, limit 1000 per month) with readings in the three locked months (of its owner, or typed in by the chairman when the owner's account is missing), and none yet in October.
- **History:** `2026-07`, `2026-08`, `2026-09` are `LOCKED` with readings for every meter. Readings of apartments without app users were entered by the chairman (`ADMIN_OVERRIDE`); Apt 13 in `2026-08` is `AUTO_ESTIMATED`. The master meters show a small loss over the apartments. Apt 14's cold water reading of `2026-09` was corrected once, so its history has two entries.
- **October (`2026-10`, `OPEN_FOR_RESIDENTS`):** Apt 1 submitted both meters and Apt 2 its cold water. Apt 15's hot water is a confirmed anomaly (31 m³, a leaking tap). **Apt 14 has submitted nothing**, so the demo can start there; a normal value is its previous value plus about 4.8 m³ (cold) or 2.2 m³ (hot). A delta above 3 × its 3-month average (about 14.4 m³ cold, 6.5 m³ hot) or above the meter limit (25 / 15 m³) triggers the two popups.
- **Communication:** an active `EMERGENCY` (hot water off) targeted at entrance 2, so Apt 14 sees the banner and Apt 2 does not; an `OFFICIAL_NOTICE` without comments; two forum topics with comments from several residents; an `APARTMENT_THREAD` from the chairman to Apt 14 with the owner's reply (the board and Apt 14 see it, Apt 2 does not); a `BOARD_TOPIC` about the keys with a reply of the board member (only the chairman and the board see it, by name). Polls: an open poll about the Saturday of the spring clean-up (one answer per apartment, all residents), answered by Apt 1. Every demo membership starts on 2024-06-01.
- **By kind** (epic E14): an `OFFICIAL_NOTICE` to the garages (`KINDS` `GARAGE`, the gate code changes on Friday: the owner of G12 sees it, the owner of Apt 14 does not); an `OFFICIAL_NOTICE` to everything (`ALL_OBJECTS`, the yard is closed on Saturday for asphalt work: everyone sees it, the owner of G12 and the tenant of P-2 too); an active `EMERGENCY` to the parking spaces (`KINDS` `PARKING`, the gate is stuck: the banner shows for the owner of Apt 14 and the tenant of P-2, not for the owner of G12); a `FORUM_TOPIC` of the board member to the parking spaces and the garages (a resident may address only the kinds they hold, section 4), with comments of the owner of Apt 14 signed `P1` and of the owner of G12 signed `T. K. (G12)`; an open poll to the parking spaces about the colour of the lines (one answer per object, all residents, nobody has answered yet): the owner of Apt 14 answers for `P1`, the tenant of P-2 for `P-2`. The clean-up poll stays a poll of the apartments (the whole building), so the owner of G12 neither sees nor answers it. The tenant of P-2 holds no shared access: no documents, no issue tracker, no chat.
- Seeding publishes and stores no domain events, so no notifications are sent, now or later.

## 6. Notifications (`notifications`), epic E1

> **Status.** Implemented (in `docs/openapi.json`): in-app notifications for emergencies,
> resolved emergencies and periods in review; the feed, preferences and the notification language
> (N2); e-mail (N3); Telegram linking, the webhook and the bindings API (N4); WebPush (N5); reading
> reminders and the deletion of old notifications (N6); unsubscribing from e-mail and the
> Telegram `/stop` (N8); messages between the board and an apartment (epic E8, task P3). **Planned** (marked below; not in
> `docs/openapi.json` yet): push to the native phone app (N7). Every current environment runs in demo mode, so only `in_app` delivers
> there and the other channels are reported unavailable. Design: [docs/epics/E1_NOTIFICATIONS.md](epics/E1_NOTIFICATIONS.md).

### How notifications reach people
- Notifications are created from domain events: a published or resolved emergency, a reading
  deadline that is close, a period sent to review, a message between the board and an apartment.
  Nobody creates them through the API.
- **Channels:** `in_app` (the feed below, always available), `email` (when the user has an
  e-mail address), `telegram`, `webpush` and *(planned, N7)* `mobile_push` (after linking, see
  below). External channels are plugins; a channel whose plugin is not in `ENABLED_PLUGINS` is
  listed as unavailable.
- **How the client learns about new notifications:** it polls `GET …/unread-count` (every 60 s
  while the tab is visible; details in docs/FRONTEND_GUIDE.md section 11). There is no WebSocket or
  server-sent events channel (owner decision 2026-10-31). A user whose app is closed is reached by
  the external channels.
- **Texts:** the in-app feed returns codes and parameters, and the frontend renders localized
  texts by `event_type` (like it does for `error_code`). On e-mail, Telegram and push an emergency
  is the post's title and body as the board wrote them; everything else (subject lines, "resolved",
  reminders, "period in review", the target line and a fixed footer with a link to the site) is a
  fixed system text in the user's `locale`. The chairman cannot change system texts. What leaves
  the system on external channels: the event type, the emergency title and body (written by the
  board), the target (e.g. "entrance 2"), the period code and due date, that a message between the
  board and an apartment exists and the apartment number, that a poll was opened and its deadline
  date, the category, entrance and status of an issue, that a notice was published, the title
  and due date of a maintenance task (to the board only), and a link to the site. Comments, forum
  posts, thread messages, notice texts, issue titles and descriptions, and author names never
  do.
- **Who gets what:**

| `event_type` | Recipients | Mandatory |
| :--- | :--- | :--- |
| `EMERGENCY_PUBLISHED` | active users of the targeted apartments, plus the chairman and board members; one notification per person and channel; never the author | yes |
| `EMERGENCY_RESOLVED` | one per `EMERGENCY_PUBLISHED` notification that was sent or was being sent when the alert was resolved (same channel and device; one being sent may still be skipped, so rarely a "resolved" comes without its alert), filtered by preferences, and only while the person can still read the alert (not after moving out of its target or after their account was emptied, task 017); never the person who resolved it | no |
| `READING_DEADLINE` | active members with `can_submit_readings` of apartments where at least one active meter has no reading in the open period; sent between 09:00 and 21:00 local time, starting `READING_REMINDER_DAYS_BEFORE` (default 2) days before the deadline day; if that window is missed, the next window before `due_date` is used, and a message that would go out at night (a retry, an outage) waits for 09:00 local time, and after `due_date` nothing is sent; once per period: once reminders were stored, members who become reachable later are not reminded | no |
| `PERIOD_REVIEW` | the chairman and accountants when a period moves to `REVIEW_BY_BOARD`, except the person who moved it | no |
| `APARTMENT_MESSAGE` | a new thread or reply (`APARTMENT_THREAD`, section 4): the active members of the thread's apartment who see the thread, except the author. A board member who is also such a member gets only this one, once | no |
| `APARTMENT_MESSAGE_TO_BOARD` | a new thread or reply written from the apartment (not by the board): the chairman and the board members, except the author and those who already get `APARTMENT_MESSAGE`. A message written by the board notifies no other board member | no |
| `POLL_OPENED` | a poll was opened (section 8): everyone who may answer it (the eligible members of the snapshot apartments, or the snapshot people), never the board member who opened it | no |
| `ISSUE_REPORTED` | an issue was reported (section 10): the chairman and the board members, never the reporter | no |
| `ISSUE_URGENT` | an urgent issue was reported (instead of `ISSUE_REPORTED`): the chairman and the board members, never the reporter | yes |
| `ISSUE_STATUS_CHANGED` | the board changed an issue's status, or merged it into another as a duplicate (section 10): its followers (the reporter and everyone who pressed "+1"), never the board member who changed it | no |
| `MAINTENANCE_DUE` | the maintenance calendar published a task or reminded of an overdue one (section 11): the chairman and the board members | no |
| `NOTICE_PUBLISHED` | an official notice was published, by hand or by the maintenance calendar (section 4): the active users of its target and the chairman and the board members (also without an apartment), once each, never its author | no |
| `STORAGE_ALMOST_FULL` | the association's files filled 70% or 90% of the room for files (section 12, epic E11 task F4): the chairman and the board members, once per threshold until the usage falls well below it again | no |
| `ENERGY_CERTIFICATE_EXPIRING` | the valid energy certificate in the accepted building passport (section 1, epic E12) expires in 180 days, in 30 days, or today (or has expired); an annulled certificate is never reported: the chairman and the board members, once per threshold and certificate; a block accepted late sends only the nearest threshold | no |
| `JOIN_REQUEST_SUBMITTED` | someone used a join code on paper (section 7, epic E13 R4c): the chairmen of the building, once per request | no |
| `BOARD_ROLE_CHANGED` | a board role (`CHAIRMAN`, `BOARD`) was given or taken, by a role change or an accepted staff invitation (section 7, task 017): every member of the board, the person concerned included, except whoever made the change, once per change; it goes out first, like an emergency, so no role changes in silence | yes |

- **Messages between the board and an apartment** follow the thread's visibility rule (section 4)
  twice: when the event is processed, and right before an external message is sent (someone who
  meanwhile moved out or left the board is skipped with `SUBJECT_NOT_FOUND`). Every message
  reaches the feed, there is no "one until read"; outside the app (e-mail, Telegram, push) at
  most one notice per person goes out in 15 minutes (`THREAD_NOTICE_COOLDOWN`, section 0 "All
  limits", backend task 018). A resident's message is held back by any notice of the apartment's
  threads, so opening new threads never floods a mailbox. A message of the board is held back only
  by the board's own notice in the same thread: residents never delay it, and each new thread of
  the board goes out. A notice that failed or was skipped does not count. The texts never
  contain the subject, the message or the author: "New message from the board", "New message in your apartment's conversation with the
  board" (a co-resident wrote) and, for the board, "New message from apartment 14". WebPush
  collapses the messages of one thread into the latest one (the collapse key is the post).
  An in-app notification stays in the feed after its recipient lost access to the thread; opening
  its subject then answers `404 POST_NOT_FOUND`.
- **A new poll** (epic E3, task V3) notifies once, when the poll opens: "The board started a poll.
  Please answer by 12.11.2026." (the local deadline date), without the title or the questions.
  Right before an external message is sent, a poll that is no longer open (closed or cancelled
  meanwhile) is skipped with `POLL_NOT_OPEN`, and a recipient who may no longer answer it (moved
  out, or no longer an owner of a targeted apartment for an owners-only poll) with
  `SUBJECT_NOT_FOUND`. The text names the poll's current deadline, so an extension made before
  sending is in it.
- **Issues** (epic E9, task I3): the texts name only the category, the location and the status,
  never the title or the description written by a resident: "New issue report: lighting,
  entrance 2", "Urgent issue report: lift, entrance 1", "The issue you follow (lighting, entrance
  2) is now: in progress." A merge tells the followers of the duplicate once: "The issue you
  follow (lighting, entrance 2) was merged into another report of the same problem; you now follow
  that one", and links to the original. When the merge also starts a `REPORTED` original
  (section 10), the original's followers, the moved ones included, get its "now: in progress"
  notice as well. Right before an external message is sent: an issue the
  recipient no longer sees is skipped with `SUBJECT_NOT_FOUND`; a report that has ended
  meanwhile (withdrawn, declined, resolved) with `ISSUE_ENDED`; an urgent alert whose flag the
  board cleared as a false alarm with `URGENT_CLEARED`; a status notice whose status is no longer
  the issue's with `STATUS_OUTDATED` (a later notice follows; after a quick round trip such as
  in progress -> waiting -> in progress, both "in progress" notices go out). `ISSUE_URGENT` is
  mandatory and goes out first, like an emergency; withdrawing, editing, "+1" and clearing the
  urgent flag notify nobody.
- **Maintenance and notices** (epic E10, task M3): `MAINTENANCE_DUE` names the task (the board's
  own title, to the board only) and its date: "Maintenance due: Inspect the fire extinguishers,
  15.04.2027", or "... overdue since 15.04.2027 (reminder 2)". The title is read right before
  sending, so a renamed task is sent with its new name. Right before an external message is
  sent: an occurrence done, skipped or cancelled meanwhile is skipped with `TASK_DONE`, a task
  paused meanwhile with `TASK_NOT_ACTIVE`, an occurrence whose date was moved meanwhile with
  `TASK_MOVED` (the move publishes or reminds again on its own), a recipient no longer on the
  board with `SUBJECT_NOT_FOUND`; a message that would go out at night waits for 09:00 local
  time. `NOTICE_PUBLISHED` says only "New notice from the board" with a link, never the
  notice's title or text; it is for the residents of the notice's target and for the board
  (who learn what a colleague published); a recipient who no longer sees the notice (moved out)
  is skipped with `SUBJECT_NOT_FOUND`, and outside the app it also waits for 09:00 at night.

- Users who join, link a channel or add a device while an emergency is active see it as the banner
  (`GET /api/v1/communication/emergencies/active`); old alerts are not sent to them on any channel.
  Recipients are resolved when the event is processed, normally seconds after it happened. If an
  `EMERGENCY_PUBLISHED` event is processed more than 1 hour after the alert (e.g. after an outage),
  only `in_app` notifications are created and nothing is sent outside the app; a resolved alert is
  skipped.
- **Demo mode.** While `DEMO_MODE_ENABLED=true` anyone can act as any user, so only `in_app`
  works: e-mail, Telegram, WebPush and mobile push are listed as unavailable (`DEMO_MODE`); linking,
  device registration and the VAPID key return `404 CHANNEL_NOT_ENABLED`; the webhook ignores
  updates (`200 {}`); and nothing is sent outside the app. All current environments (local, dev, prod) run in demo mode, so the frontend
  will see only `in_app` until a real login exists.
- Delivery is **at least once**: after a crash a message may arrive twice, but is not lost.

**Default preferences** (`mandatory` events cannot be switched off):

| `event_type` | `in_app` | `email` | `telegram` | `webpush` |
| :--- | :--- | :--- | :--- | :--- |
| `EMERGENCY_PUBLISHED` (mandatory) | on | on | on | on |
| `EMERGENCY_RESOLVED` | on | off | on | on |
| `READING_DEADLINE` | on | on | on | on |
| `PERIOD_REVIEW` | on | on | off | off |
| `APARTMENT_MESSAGE` | on | on | on | on |
| `APARTMENT_MESSAGE_TO_BOARD` | on | off | off | off |
| `POLL_OPENED` | on | on | on | on |
| `ISSUE_REPORTED` | on | off | off | off |
| `ISSUE_URGENT` (mandatory) | on | on | on | on |
| `ISSUE_STATUS_CHANGED` | on | on | on | on |
| `MAINTENANCE_DUE` | on | off | off | off |
| `NOTICE_PUBLISHED` | on | on | on | on |
| `STORAGE_ALMOST_FULL` | on | on | off | off |
| `ENERGY_CERTIFICATE_EXPIRING` | on | on | off | off |
| `JOIN_REQUEST_SUBMITTED` | on | on | off | off |
| `BOARD_ROLE_CHANGED` (mandatory) | on | on | on | on |

The board is notified quietly (owner decision, epic E8): only in the app by default; each board
member can switch on e-mail, Telegram or WebPush in the preferences. The same holds for new issue
reports, but not for urgent ones (epic E9).

*(Planned, N7:)* `mobile_push` takes the same defaults as `webpush`.

### Notification object (`NotificationView`)
```json
{
  "id": "uuid",
  "event_type": "EMERGENCY_PUBLISHED",
  "subject_type": "post",
  "subject_id": "uuid",
  "params": { "category": "WATER_SHUTOFF", "target_scope": "ENTRANCE", "target_entrance": 2 },
  "created_at": "2026-10-25T10:00:00Z",
  "read_at": null
}
```
- `subject_type` `post` links to `GET /api/v1/communication/posts/{subject_id}`; `period` links to
  the readings of that period (`params.period_code`); `poll` links to
  `GET /api/v1/governance/polls/{subject_id}`; `issue` links to
  `GET /api/v1/issues/{subject_id}` (for a merge notice, the original); `maintenance_task` links
  to `GET /api/v1/maintenance/tasks/{subject_id}`; `storage` (the subject is the building) links
  to `GET /api/v1/files/usage`; `building` (the subject is the building) links to the building
  passport (`registry_facts` of `GET /api/v1/property/building`); `join_request` links to the
  waiting join requests (`GET /api/v1/auth/join-requests`; the request may be decided already).
- `params` by `event_type`: emergencies `category`, `target_scope`, `target_entrance`, `target_kinds` (the kinds of a `KINDS` target, an empty list otherwise; absent in rows stored before epic E14);
  `READING_DEADLINE` `period_code`, `due_date`; `PERIOD_REVIEW` `period_code`;
  `APARTMENT_MESSAGE` and `APARTMENT_MESSAGE_TO_BOARD` `apartment_id`, `apartment_number`,
  `apartment_kind` (absent in rows stored before epic E14: an apartment) and `from_board` (`true`: the board wrote; `false`: a resident of the apartment wrote). The subject
  is the thread (`subject_type` `post`), also for a reply; `POLL_OPENED` `closes_at` (the
  deadline when the poll opened, UTC; the board may extend it later, the poll has the current one);
  `ISSUE_REPORTED` and `ISSUE_URGENT` `category`, `entrance` (or `null`);
  `ISSUE_STATUS_CHANGED` `category`, `entrance`, `status` (the new one) and `merged` (`true` for
  the merge notice, whose `status` is `DUPLICATE`); `MAINTENANCE_DUE` `occurrence_id`,
  `due_date`, `overdue` and `reminder_number` (0 for the publication; the title is loaded with
  the task); `NOTICE_PUBLISHED` none (the subject is the notice, `post`); `STORAGE_ALMOST_FULL`
  `threshold` (70 or 90, percent of the room for files), `used_percent` (an integer, percent of
  the whole quota, as `GET /api/v1/files/usage` shows it); `ENERGY_CERTIFICATE_EXPIRING`
  `valid_until` (a date), `days_left` (an integer, 0 or less when it has expired) and `threshold`
  (180, 30 or 0); `JOIN_REQUEST_SUBMITTED` `apartment_number` and `apartment_kind` (absent
  before epic E14: an apartment; never the name, phone or e-mail of the person);
  `BOARD_ROLE_CHANGED` `previous_role` and `building_role` (roles only; who it was, and who made
  the change, the board reads in the membership log). Its subject is the building.
- Contains no names, titles or bodies; the frontend loads the post if it needs the title.

### `GET /api/v1/notifications/feed?unread_only=false&limit=50&offset=0`
The caller's in-app notifications as a JSON array of `NotificationView`, newest first
(`created_at`, then `id`). `limit` 1..100
(default 50), `offset` 0..100000. Notifications older than `NOTIFICATIONS_RETENTION_DAYS`
(default 180) are deleted.

### `GET /api/v1/notifications/unread-count`
`{"unread": 3}`, for the badge on the bell icon. This is the endpoint the client polls (every 60 s
while the tab is visible, plus once when it becomes visible again); it is one indexed count, so
polling is cheap.

### `POST /api/v1/notifications/feed/{notification_id}/read`
Marks one notification read. Idempotent: the first `read_at` is kept. Response
`{"id": "uuid", "read_at": "2026-10-25T10:05:00Z"}`. Someone else's or unknown id:
`404 NOTIFICATION_NOT_FOUND`.

### `POST /api/v1/notifications/feed/read-all`
Marks all the caller's unread notifications read. Response `{"updated": 3}`.

### `GET /api/v1/notifications/preferences`
The full matrix with defaults filled in, plus which channels can reach the caller.
```json
{
  "channels": [
    { "channel": "in_app", "available": true, "reason": null },
    { "channel": "email", "available": true },
    { "channel": "telegram", "available": false, "reason": "NOT_LINKED" },
    { "channel": "webpush", "available": false, "reason": "CHANNEL_NOT_ENABLED" }
  ],
  "preferences": [
    { "event_type": "EMERGENCY_PUBLISHED", "channel": "email", "enabled": true, "mandatory": true }
  ]
}
```
- `reason` when not available, first match wins: `DEMO_MODE`, `CHANNEL_NOT_ENABLED`, then `NO_EMAIL`
  (e-mail) or `NOT_LINKED` (Telegram, WebPush, mobile push).
- `preferences` always has all 56 combinations of `event_type` and `channel` (70 once
  `mobile_push` exists, N7).

### `PUT /api/v1/notifications/preferences`
Request: `{"preferences": [{"event_type": "PERIOD_REVIEW", "channel": "telegram", "enabled": true}]}`.
Only the listed combinations change. Response: the same body as the `GET`.
- All or nothing, in one transaction. An empty list changes nothing.
- The same combination twice in one request, or more entries than there are combinations:
  `422 VALIDATION_ERROR`.
- Switching off a mandatory combination: `422 PREFERENCE_MANDATORY` (nothing is changed);
  `enabled: true` on it is accepted and changes nothing.
- A value equal to the default removes the stored row (only deviations are stored).
- A preference for an unavailable channel can be stored; it applies once the channel is linked.

### Unsubscribing from e-mail (N8)
Every e-mail of a **non-mandatory** event (`EMERGENCY_RESOLVED`, `READING_DEADLINE`,
`PERIOD_REVIEW`, `APARTMENT_MESSAGE`, `APARTMENT_MESSAGE_TO_BOARD`, `POLL_OPENED`, `ISSUE_REPORTED`,
`ISSUE_STATUS_CHANGED`, `MAINTENANCE_DUE`, `NOTICE_PUBLISHED`, `STORAGE_ALMOST_FULL`,
`ENERGY_CERTIFICATE_EXPIRING`, `JOIN_REQUEST_SUBMITTED`) lets the person stop that kind of e-mail without signing in. One unsubscribe turns
off exactly one preference: that `event_type` on `email` (owner decision 2026-11-04). The other
channels and the other e-mails stay as they are; the person turns it back on in the preferences.
- **In the e-mail:**
  - a line above the footer, "Stop these e-mails: `<PUBLIC_BASE_URL>/unsubscribe#<token>`". That
    page of the frontend shows one button; nothing happens without the click, so link scanners
    that open every link unsubscribe nobody;
  - the headers of RFC 8058, so mail clients show their own unsubscribe button:
    `List-Unsubscribe: <PUBLIC_BASE_URL/api/v1/notifications/unsubscribe?token=<token>>` and
    `List-Unsubscribe-Post: List-Unsubscribe=One-Click`. The mail provider signs them with DKIM
    (the provider's setting; without DKIM large mail services ignore the headers).
- **Mandatory e-mails** (`EMERGENCY_PUBLISHED`) carry neither the link nor the headers. Their
  text ends, above the footer, with "Emergency alerts cannot be turned off in the settings."
- The headers go out only when `PUBLIC_BASE_URL` is `https://` (RFC 8058 requires an HTTPS URI);
  the link in the text is always there.
- **The token** (43 characters, base64url, only its canonical spelling is accepted) is the delivery id and an HMAC of it with
  `NOTIFICATIONS_HASH_SECRET` and a prefix of its own (`unsubscribe:`), so it never matches an
  address hash. It works as long as its delivery row exists (`NOTIFICATIONS_RETENTION_DAYS`,
  default 180); an older e-mail's link no longer works (accepted: by then the mail is old).
  Nothing about it is stored.

#### `POST /api/v1/notifications/unsubscribe?token=<token>`
No authentication and no CSRF header: mail clients call it with the form body
`List-Unsubscribe=One-Click`; the frontend page calls it with no body. Any body is ignored.
- Response `200 {"event_type": "READING_DEADLINE", "channel": "email"}`: the preference is off.
  Idempotent: the same link again answers the same, also when the preference is already off or the
  person switched it on again meanwhile (then it is off again).
- `400 INVALID_LINK`: a malformed token, a wrong HMAC, a delivery that no longer exists, a
  delivery that is not an e-mail of a non-mandatory event, or a closed account. The cause is never
  told.
- `422 VALIDATION_ERROR`: no `token`, or one longer than 128 characters.
- `GET` on this path is not allowed (`405`): only a POST changes anything.
- Works in demo mode too (no e-mail goes out there, so no link exists).

### `PATCH /api/v1/property/me/locale`
(Module `property`.) Request `{"locale": "ru"}`; `"et"`, `"ru"`, `"en"` or `null` for the instance
default. Response `{"locale": "ru"}`. Anything else: `422 VALIDATION_ERROR`.

### `GET /api/v1/notifications/bindings`
The caller's active bindings: `[{"binding_id": "uuid", "channel": "webpush", "label": "Chrome on
Android", "created_at": "..."}]`. Chat ids, endpoints and FCM tokens are never returned.

### `DELETE /api/v1/notifications/bindings/{binding_id}`
Unlinks a chat or device (`revoked_at` is set, the stored address is wiped). Response
`204 No Content`; queued messages for it are skipped. Someone else's, unknown or already revoked:
`404 BINDING_NOT_FOUND`. **The client deletes its own WebPush binding on logout** and also calls
`PushSubscription.unsubscribe()`, so a shared browser stops receiving the previous user's alerts even
if the token has already expired (the push service then answers 410 and the binding is revoked).
The phone app does the same with its mobile push binding and also deletes its FCM token
(`deleteToken`).

### Telegram linking
#### `POST /api/v1/notifications/telegram/link-code`
Response `201 Created`:
```json
{ "code": "K7Q2M9XA", "expires_at": "2026-10-25T10:10:00Z", "deep_link": "https://t.me/<bot_username>?start=K7Q2M9XA" }
```
- 8 characters of Crockford base32 (`0-9`, `A-Z` without `I L O U`), case-insensitive; valid
  10 minutes, single use. The code is shown once; only its hash is stored.
- At most 5 codes per user per hour: `429 RATE_LIMITED` with `retry_after_seconds` and a
  `Retry-After` header.
- Plugin `common.telegram` not enabled: `404 CHANNEL_NOT_ENABLED`.
- The user opens the deep link (or sends `/start <code>` to the bot). On success the bot replies
  and the binding appears in `GET …/bindings` with the label `Telegram`. The bot's replies
  ("linked", "already linked", "wrong, used or expired code") are system texts in the user's
  language (the instance default for a wrong code); group chats and chats over the attempt limit
  get no reply at all. A bare `/start` (the bot opened without the link) gets a hint to create a
  code on the site and does not count as an attempt.
- **`/stop`** (N8) in a private chat unlinks it: its binding is revoked like
  `DELETE …/bindings/{id}`, queued messages for it are skipped, and the bot replies "unlinked" in
  the user's language. A chat that is not linked gets the hint to link it. It does not count as a
  `/start` attempt. The "linked" reply mentions `/stop`.
- **One Telegram chat per user.** Redeeming a code runs in one transaction that takes advisory
  locks in a fixed order, first the user, then the chat, so two chats redeeming codes of the same
  user at once are serialized. A unique-index conflict that still happens becomes a bot reply, and
  the webhook still answers `200`.
  - the chat is already linked to this user: the code is used up, the binding stays, the bot
    replies "already linked";
  - the user has another chat linked: that binding is revoked, the new chat is linked;
  - the chat is linked to another user: that binding is revoked and the chat moves to this user
    (the same rule as WebPush).

#### `POST /api/v1/notifications/telegram/webhook`
Called by Telegram, **not by the frontend**; no user authentication.
- Accepted only with the header `X-Telegram-Bot-Api-Secret-Token` equal to
  `TELEGRAM_WEBHOOK_SECRET` (constant-time comparison). Missing header, wrong secret or disabled
  plugin: `404 NOT_FOUND`, like an unknown route. The app refuses to start with `common.telegram`
  enabled and a secret shorter than 32 characters or outside `[A-Za-z0-9_-]`, so the webhook can
  never be open.
- With a valid secret the response is always `200 {}`, also for ignored updates, so Telegram does
  not retry.
- Body limit 64 KB. Only private chats (`chat.type == "private"`) can link; group chats get no
  binding. At most 10 `/start` attempts per chat per hour; a wrong, used or expired code links
  nothing.
- The webhook is registered with Telegram by an admin command, not on startup:
  `uv run python -m src.plugins.common.telegram set-webhook` (in the backend container) calls
  `setWebhook` with `PUBLIC_BASE_URL` + this path, `secret_token` = `TELEGRAM_WEBHOOK_SECRET` and
  `allowed_updates: ["message"]`; `webhook-info` shows Telegram's view. Dev and prod use different
  bots.

### WebPush
Push to a browser or an installed PWA (RFC 8030), encrypted end to end (RFC 8291, `aes128gcm`):
the push service of the browser vendor sees neither the text nor the link. The server identifies
itself with VAPID (RFC 8292). Client steps: docs/FRONTEND_GUIDE.md section 11.

#### `GET /api/v1/notifications/webpush/vapid-public-key`
`{"public_key": "BEl6..."}` (base64url, 65 bytes) for `pushManager.subscribe`. Plugin
`common.webpush` not enabled, or demo mode: `404 CHANNEL_NOT_ENABLED`. A new key pair (one per
environment) comes from `uv run python -m src.plugins.common.webpush generate-vapid-keys`. After a
key change the push services reject the old subscriptions (`WEBPUSH_AUTH_FAILED`, not revoked: a
configuration error must not wipe every device), so the client compares keys on page load and
subscribes again (docs/FRONTEND_GUIDE.md section 11).

#### `POST /api/v1/notifications/webpush/subscriptions`
Request: the browser's `PushSubscription.toJSON()` plus a label:
```json
{ "endpoint": "https://fcm.googleapis.com/fcm/send/...", "keys": { "p256dh": "...", "auth": "..." }, "label": "Chrome on Android" }
```
- Response `201 Created` with the binding (`binding_id`, `channel`, `label`, `created_at`); the same
  endpoint again for the same user returns `200` with the existing binding, updated with the new
  `keys` and `label`.
- If the endpoint is active for another user, that binding is revoked and the endpoint moves to the
  caller.
- Runs in one transaction under advisory locks, first the user, then the endpoint, so concurrent
  subscriptions end with one active binding per endpoint and never with an error.
- At most 10 active devices per user, checked under the user lock: `409 DEVICE_LIMIT_REACHED`.
- Limits: `endpoint` at most 2048 characters; `keys.p256dh` base64url of 65 bytes (an uncompressed
  P-256 point, first byte `0x04`), `keys.auth` base64url of 16 bytes; otherwise
  `422 VALIDATION_ERROR`. `expirationTime` and unknown fields are ignored.
- Plugin `common.webpush` not enabled, or demo mode: `404 CHANNEL_NOT_ENABLED`.
- **Endpoint check** (`422 INVALID_PUSH_ENDPOINT`): `https` only, no user info, default port, no IP
  address as host, a lower-case host name without punycode labels, and the host must be a known push service (`fcm.googleapis.com`,
  `updates.push.services.mozilla.com`, `*.notify.windows.com`, `web.push.apple.com`; a wildcard
  matches sub-domains only at a dot boundary). `label` 1..100 characters, safe text.
- A push service answering `404` or `410` revokes the binding.
- **What a push carries** (the service worker's `push` event, JSON):
  `{"v": 1, "event_type": "EMERGENCY_PUBLISHED", "title": "...", "body": "...", "url": "<PUBLIC_BASE_URL>", "tag": "post:<id>", "urgent": true}`.
  `title` and `body` are the same texts as on the other external channels, without the e-mail
  footer; a long body is cut to fit one push message (about 4 KB) and then ends with an ellipsis
  (U+2026). `tag` is the same for a post's alert and its "resolved", so the newer notification
  replaces the older.
  Emergencies are sent with `Urgency: high` and expire after 1 hour (`TTL`); everything else is
  `normal` and expires after 24 hours.

### Mobile push *(planned, N7)*
Push to the native phone app (a native app or a wrapper of the Vue client, e.g. Capacitor) through
Firebase Cloud Messaging (FCM); FCM reaches iOS through APNs. A PWA uses WebPush instead. Plugin
`common.fcm_push`, channel `mobile_push`. Design: docs/epics/E1_NOTIFICATIONS.md 6.4.

#### `POST /api/v1/notifications/mobile-push/devices`
Called by the phone app after login, with the FCM registration token of the device:
```json
{ "token": "dQw4w9WgXcQ:APA91b...", "platform": "android", "label": "Pixel 8", "replaces_binding_id": null }
```
- `platform`: `android` or `ios`. On iOS the app sends the **FCM** token (from the Firebase
  Messaging SDK, e.g. `@capacitor-firebase/messaging`; the stock `@capacitor/push-notifications`
  returns the raw APNs device token, which does not work).
- Response `201 Created` with the binding (`binding_id`, `channel`, `label`, `created_at`); the same
  token again for the same user returns `200` with the existing binding and the new `label`.
- If the token is active for another user (a shared phone), that binding is revoked and the token
  moves to the caller. The same advisory lock order as WebPush (user, then token).
- **Token refresh:** FCM may rotate the token. The app registers the new token with
  `replaces_binding_id` set to its previous binding (it keeps `binding_id` locally). That binding is
  revoked in the same transaction before the device limit is checked, so a user at the limit keeps
  receiving pushes. Only the caller's own active `mobile_push` binding is replaced; any other id
  (someone else's, another channel, unknown or already revoked) is ignored, and a malformed UUID is
  `422 VALIDATION_ERROR`.
  A stale token is revoked anyway when FCM answers `UNREGISTERED`.
- At most 10 active mobile devices per user: `409 DEVICE_LIMIT_REACHED`.
- `token` 1..4096 characters of `[A-Za-z0-9_:-]`; `label` 1..100 characters, safe text; otherwise
  `422 VALIDATION_ERROR`. The token is opaque data, never a URL: the server only ever calls the
  fixed FCM host, so no endpoint check is needed.
- Plugin `common.fcm_push` not enabled or demo mode: `404 CHANNEL_NOT_ENABLED`.
- FCM answering `UNREGISTERED` or `SENDER_ID_MISMATCH` revokes the binding.

### Error codes of this section
`NOTIFICATION_NOT_FOUND`, `PREFERENCE_MANDATORY`, `CHANNEL_NOT_ENABLED`, `BINDING_NOT_FOUND`,
`RATE_LIMITED`, `DEVICE_LIMIT_REACHED` and `INVALID_PUSH_ENDPOINT` are all live (mobile push, N7,
reuses `DEVICE_LIMIT_REACHED`); the unsubscribe (N8) reuses `INVALID_LINK` of section 7.
| Status | `error_code` |
| :--- | :--- |
| 400 | `INVALID_LINK` |
| 404 | `NOTIFICATION_NOT_FOUND`, `BINDING_NOT_FOUND`, `CHANNEL_NOT_ENABLED` |
| 409 | `DEVICE_LIMIT_REACHED` |
| 422 | `PREFERENCE_MANDATORY`, `INVALID_PUSH_ENDPOINT` |
| 429 | `RATE_LIMITED` (new status; the body has `retry_after_seconds`, plus a `Retry-After` header) |

---

## 7. Login and accounts (`auth`), epic E7 *(in progress)*

> **Status.** Contract of task A1 (issue #64). **Live** (in `docs/openapi.json`):
> - since A2 (#65): `POST …/refresh`, `POST …/logout`, `GET` / `DELETE …/sessions`, and the
>   session check of access tokens;
> - since A3 (#66): signing in with an e-mail link, `POST …/magic-link` and
>   `POST …/magic-link/redeem`;
> - since A4 (#67): invitation links in `…/magic-link/redeem`, registration, invitations,
>   accepting, residents, the chairman's list of people, roles, ending memberships, closing
>   accounts, and the first-chairman command;
> - since A5 (#68): the optional password, `POST …/password/login` and `GET` / `PUT` / `DELETE
>   …/password`.
>
> Design and reasons: [docs/epics/E7_LOGIN.md](epics/E7_LOGIN.md). Every
> environment stays in demo mode for now (section 5); these endpoints work there too.

### Rules for every endpoint of this section
- **No demo header.** `X-Demo-User-Id` never authenticates any endpoint of this section.
  Endpoints marked "signed in" need `Authorization: Bearer` from a sign-in, so in demo mode the
  account pages ("My residents", "People", "Security") need a real sign-in, not the role switcher.
- **CSRF:** a request that uses or sets the refresh cookie must send `X-Requested-With` (any
  non-empty value; the frontend sends `fetch`), otherwise `403 CSRF_CHECK_FAILED`. These are:
  - `…/magic-link/redeem`, `…/registration` and `…/password/login`, which set the cookie;
  - `…/refresh`, `…/logout` and `DELETE …/sessions`, which use it.
  The API sends no CORS headers, so other origins can never make credentialed calls.
- **Refresh cookie:** `__Secure-refresh`, `HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth`, no
  `Domain`. It lives 7 days, every refresh extends it, and a session ends after 90 days at the
  latest.
- **E-mail addresses** are matched in canonical form: trimmed, NFKC, lower case. `email` is at
  most 254 characters; otherwise `422 VALIDATION_ERROR`.
- **No answer reveals whether an e-mail has an account,** neither its body, its status nor its
  timing. The only exceptions reach only the holder of an invitation link, i.e. the mailbox
  owner: the redeem answers `REGISTRATION_REQUIRED` / `SIGN_IN_TO_ACCEPT`, and the registration
  `409`.
- **Limits** answer `429 RATE_LIMITED` with `retry_after_seconds` and `Retry-After`, except where
  a limit is silent (marked below). The client IP address comes from `X-Forwarded-For`: Caddy sets
  it and uvicorn trusts it (`--proxy-headers`), and the backend port is never exposed directly.
- **Status 400** is new in this API (`INVALID_LINK`).
- **Never cached:** every successful answer with a body carries `Cache-Control: no-store`.

### E-mail addresses
Every e-mail field of this section (and a bulk list's e-mail column) is checked for a basic shape
only (owner decision 2026-11-22: whether a mailbox exists is never known): one `@`; before it at
most 64 characters (letters of any script, digits and ``. ! # $ % & ' * + / = ? ^ _ ` { | } ~ -``)
without a dot at either end or two in a row; after it labels of letters, digits and inner hyphens,
separated by single dots, the last at least two characters and not only digits; at most 254
characters. It is stored and matched in canonical form (trimmed, NFKC, lower case). Anything else
is `422 VALIDATION_ERROR` (the bulk row outcome `INVALID_EMAIL`).

### Session object (`SessionResponse`)
Returned when someone signs in; the refresh cookie is set in the same response.
```json
{ "access_token": "eyJ...", "token_type": "Bearer", "expires_in": 900, "session_id": "uuid" }
```
- The access token is a JWT with `sub`, `sid` (the session), `auth_time` (when the person signed
  in, as a UNIX time), `iat`, `exp` and `typ = "access"`, and it lives 15 minutes.
- The client keeps it in memory only.
- A token whose session is revoked, expired or belongs to another user is rejected:
  `401 INVALID_TOKEN`.

### `POST /api/v1/auth/magic-link`
Request `{"email": "ivan@example.com"}`. Response always `202 {"accepted": true}`.
- **The work happens after the response:**
  - for an active account, an e-mail with a one-time sign-in link, valid 15 minutes, goes out;
  - for an e-mail with only pending invitations, each of them is sent again with a new link and
    the same expiry (the old links stop working);
  - otherwise nothing is sent.
- **Silent limits:** 5 per e-mail and IP address together per hour, 20 per e-mail per day, 20 per
  IP address per hour. Over a limit the answer is still `202` and nothing is sent. Past the limit
  of the address, the request starts no work at all, so a flood cannot delay other people's links.
  - Counting the e-mail together with the IP address means somebody else's requests cannot use up
    a person's links; the daily cap stops mail bombing.
  - A person who is still signed in is not affected.
- Each link works once; a newer link does not cancel an older one.
- **Demo mode:** sends only with `AUTH_MAIL_IN_DEMO=true` (ARCHITECTURE 4.6).

### `POST /api/v1/auth/magic-link/redeem`
Redeems a link from an e-mail. The client takes `token` from the URL fragment. Request
`{"token": "..."}`. The token must be a sign-in or an invitation token; registration tokens are
refused. Responses `200`:
- **A sign-in link:**
  `{"status": "SIGNED_IN", "session": SessionResponse}`, with the cookie. The link is used up.
- **An invitation, and no account has its e-mail:**
  `{"status": "REGISTRATION_REQUIRED", "registration_token": "...", "expires_in": 1800, "invitation": InvitationPreview}`.
  - No session yet.
  - Each such redeem creates a new registration token and deletes the previous one.
  - The invitation link stays valid until the invitation is accepted, so closing the tab only
    means opening the link again.
- **An invitation, and an account has its e-mail:**
  `{"status": "SIGN_IN_TO_ACCEPT", "invitation": InvitationPreview}`. Nothing is applied and the
  link is not used up. The person signs in the usual way and then accepts with
  `POST /auth/invitations/accept`. An invitation link never creates a session for an existing
  account.
- `InvitationPreview` is `{"kind": "OWNER", "apartment_number": "14", "building_role": null, "country_code": "EE"}`;
  `country_code` (the building's, ISO 3166-1 alpha-2) is the default country of the phone field
  of the registration.

Errors:
- `400 INVALID_LINK`: unknown, used or expired link, or an invitation that no longer applies. The
  cause is never told.
- `403 CSRF_CHECK_FAILED`.
- `429 RATE_LIMITED`: 20 redeem attempts per IP address per hour.

### `POST /api/v1/auth/registration`
Completes the registration of an invited person and signs them in. Request:
```json
{ "registration_token": "...", "full_name": "Ivan Petrov", "phone": null, "locale": "et", "privacy_display_mode": "APARTMENT_ONLY" }
```
- `full_name`: 1..255 characters, safe text.
- `phone`: optional; a phone number with the country code (section 0, "Phone numbers"), stored
  in E.164 form. `null` or a blank text: no phone.
- `locale`: `et` / `ru` / `en`.
- `privacy_display_mode`: as in section 1. It is ignored for `STAFF` invitations, which create no
  membership; the default is `APARTMENT_ONLY`.

Response `200 {"status": "SIGNED_IN", "session": SessionResponse}`, with the cookie. In one
transaction it creates the account with the membership or the role, marks the invitation
accepted, and uses up its link.

Errors:
- `400 INVALID_LINK`: the registration token is unknown, used or older than 30 minutes, or the
  invitation no longer applies.
- `409 EMAIL_ALREADY_REGISTERED`: an account with this e-mail was created in the meantime. The
  person signs in and accepts instead. Only the invited person can reach this.
- `422 VALIDATION_ERROR`.

### `POST /api/v1/auth/password/login`
Request `{"email": "...", "password": "..."}`. Response `200 SessionResponse`, with the cookie.
- **The password** is compared after NFKC normalisation, so the same letter typed on different
  keyboards matches; spaces and any script (Latin, Cyrillic...) are kept as typed. A field longer
  than 1024 characters is `422 VALIDATION_ERROR`.
- `401 INVALID_CREDENTIALS` for every failure: unknown e-mail, wrong password, no password set,
  inactive account. The timing is the same for all of them.
- `429 RATE_LIMITED`:
  - after 5 failures within 24 hours for the e-mail and IP address together, or 30 for the IP
    address, each further attempt waits a growing delay: 30 seconds after the last failure,
    doubling with each further failure, at most 15 minutes. A successful sign-in resets the count
    of that e-mail and IP address together. The check runs before the e-mail is looked up, so it
    is the same for known and unknown e-mails. A day-long window lets the delay really reach its
    cap: about 100 guesses a day for an e-mail and address, about 130 for an address;
  - after 100 failures for an e-mail within 24 hours, counted since its last successful sign-in
    (with the password or an e-mail link), the password of that e-mail is refused until its owner
    signs in with an e-mail link once (a flag on the password identity). That sign-in also starts
    the count again. While refused, the answer is the same `401 INVALID_CREDENTIALS` with the
    same timing, as for any other failure;
  - at once, with `retry_after_seconds` 5, when more than 32 password checks already wait for
    the server. This depends only on the load, never on the e-mail;
  - **Accepted residual risk:** the silent daily cap on links (20 per e-mail) means a persistent
    attacker can block a person's new sign-ins for at most a day. A person who is still signed in
    is not affected.

### `GET /api/v1/auth/password` (signed in)
Tells the Security page whether the caller has a password. Response `200 {"is_set": true}`. It
describes only the caller's own account, so it reveals nothing about other e-mails. `is_set` stays
`true` while the password is refused after too many failures (see the login above): signing in
with an e-mail link once lifts that.

### `PUT /api/v1/auth/password` (signed in)
Sets or changes the password. Request `{"new_password": "...", "current_password": "..."}`.
- `current_password` is needed only when the sign-in (`auth_time`) is older than 10 minutes. A
  token without `auth_time` always needs it.
- `new_password`: 15 to 128 characters (Unicode code points) after NFKC normalisation, and not on
  the list of common passwords. Otherwise `422 PASSWORD_TOO_WEAK` with `reason`: `TOO_SHORT`,
  `TOO_LONG` or `TOO_COMMON`, e.g.
  `{"error_code": "PASSWORD_TOO_WEAK", "message": "...", "reason": "TOO_SHORT"}`.
  - The list is compared ignoring case and spaces. A password with fewer than 5 different
    characters (`aaaaaaaaaaaaaaa`, `abababababababab`) is `TOO_COMMON` too.
  - No composition rules: a phrase of a few words is a good password.
  - A field longer than 1024 characters is `422 VALIDATION_ERROR`.
- Response `204 No Content`. All other sessions of the user are revoked, and a "your password was
  changed" e-mail goes out.
- `403 REAUTHENTICATION_REQUIRED`: the sign-in is too old, and `current_password` is missing or
  wrong. A wrong one counts toward the login throttling (`429 RATE_LIMITED`), and while the
  password is refused after too many failures, `current_password` counts as wrong.
- **Forgotten password:** sign in with an e-mail link, then call this within 10 minutes.

### `DELETE /api/v1/auth/password` (signed in)
Removes the password, so only the e-mail link signs in. Request `{"current_password": "..."}` with
the same rule as above.
- Response `204`. The other sessions are revoked and the "your password was changed" e-mail goes
  out.
- Also `204` when no password is set, without any check; then nothing is revoked or sent.
- `403 REAUTHENTICATION_REQUIRED` as above.

### `POST /api/v1/auth/refresh`
Needs the refresh cookie and `X-Requested-With`. Response `200 SessionResponse`, with the rotated
cookie.
- **Grace window:** within 60 seconds after a rotation, the token just replaced gets a new access
  token for the same session and no `Set-Cookie`, so tabs that refresh at the same time stay
  signed in.
- `401 SESSION_EXPIRED`, and the cookie is cleared:
  - no cookie, an unknown or expired one, or a revoked session;
  - a rotated token used again after the grace window, which counts as theft and revokes the
    session.
- The client calls it on page load, before an access token runs out, and after a
  `401 INVALID_TOKEN`.

### `POST /api/v1/auth/logout`
Needs the cookie and `X-Requested-With`; no access token. It revokes the session and clears the
cookie. Always `204`, also without a valid cookie.

### `GET /api/v1/auth/sessions` (signed in)
The user's active sessions, newest first:
```json
[ { "session_id": "uuid", "device_kind": "DESKTOP_BROWSER", "auth_method": "MAGIC_LINK", "authenticated_at": "...", "last_used_at": "...", "current": true } ]
```
- `device_kind`: `DESKTOP_BROWSER`, `MOBILE_BROWSER`, `UNKNOWN`, coarsely derived from the
  `User-Agent`. The frontend localizes it.
- `auth_method`: `MAGIC_LINK`, `PASSWORD`, `REGISTRATION`.
- `current` is `false` for every row when the token has no `sid`.

### `DELETE /api/v1/auth/sessions/{session_id}` and `DELETE /api/v1/auth/sessions` (signed in)
- **One session:** `204`. Someone else's, unknown or already ended: `404 SESSION_NOT_FOUND`.
- **Without an id:** all sessions of the user end, the current one included ("sign out
  everywhere"). `204`, the cookie is cleared, and `X-Requested-With` is needed.

### Invitations
An invitation is the only way into the system, and the only way an account gets another apartment
or a staff role. Who invites whom:

| Inviter | `kind` | Body | Effect when accepted |
| :--- | :--- | :--- | :--- |
| Chairman | `OWNER` | `{"kind": "OWNER", "email", "apartment_number": "14", "apartment_kind": "GARAGE"}` | an `OWNER` membership in that object; `apartment_kind` is optional (`APARTMENT` by default), since a number repeats across kinds; no object of that kind and number is `404 APARTMENT_NOT_FOUND` |
| Chairman | `STAFF` | `{"kind": "STAFF", "email", "building_role": "BOARD"}` (`BOARD`, `ACCOUNTANT`, `CHAIRMAN`) | the building role, if the account has none yet |
| Owner of the apartment | `TENANT` | `{"kind": "TENANT", "email", "apartment_id": "uuid"}` | a `TENANT` membership (`can_vote = false`) |

Board members do not invite. Family members (`RESIDENT`) are not invited (owner decision); a `RESIDENT` membership exists for apartments only. Owners and tenants exist for every kind: the owner of a parking space or a garage invites its tenant as for an apartment.

**Invitation object (`InvitationView`):**
```json
{ "invitation_id": "uuid", "kind": "TENANT", "email": "new@example.com", "apartment_id": "uuid", "apartment_number": "14", "building_role": null, "status": "PENDING", "mine": true, "locale": "en", "delivery": "SENT", "created_at": "...", "expires_at": "..." }
```
- **`locale`:** the language picked for this invitation (`DEFAULT_LOCALE` or `en`), or `null`
  when none was picked (the instance default is used). See "The language of an invitation".
- **`delivery`:** `QUEUED` while its e-mail waits in the queue (also after failed attempts, and
  when it expired before it could be sent), `SENT` once the mail server accepted it, `FAILED`
  when the queue gave up after 8 refusals in a row (a resend queues it again). See "The
  invitation queue".
- **`status`:**
  - `PENDING`;
  - `ACCEPTED`;
  - `EXPIRED` (the 7 days passed);
  - `NO_LONGER_VALID`: a `TENANT` invitation whose apartment has no active owner any more, or is
    gone. `TENANT` invitations are sent on behalf of the apartment's owners, so a resend by a
    co-owner keeps them valid; `OWNER` and `STAFF` invitations are sent on behalf of the board and
    stay valid while the building has an active chairman. `NO_LONGER_VALID` rows do not count
    toward the tenant limit.
  An invitation sent by the system (the first-chairman command, no inviter) always applies: a
  new installation has no chairman yet.
- **`email`** is shown in full only to the person who typed it in, and masked to everyone else who
  may see the invitation (co-owners, the chairman, another chairman): `n***@example.com`.

#### The language of an invitation (epic E13, task R4a)
- Every way of inviting takes an optional language: `locale` in the body of `POST`, a third
  column in the bulk list. Offered are the instance default (`DEFAULT_LOCALE`, in Estonia the
  state language) and `en`; any other value is `422 VALIDATION_ERROR` (one in the bulk list is
  the row outcome `INVALID_LOCALE`). Without one, the invitation stores `null`.
- The language is stored on the invitation and used for every send of it until it is accepted.
- **The e-mail's language,** the first that applies: the language of the account with that
  e-mail, if one exists (unchanged: only the mailbox owner sees which); the invitation's
  `locale`; `DEFAULT_LOCALE`. It is decided when the e-mail goes out.
- **Every language of the platform in one e-mail** (owner, 2026-12-03): the invitee may not read
  the e-mail's language, and nothing else tells which language they read. So the e-mail's text is
  followed by the same text in the platform's other languages (`et`, `ru`, `en`): first the
  e-mail's language, then English, then the rest, each block separated by a line `---`. The
  subject joins the subjects in the same order with ` / `; the footer is written once, in the
  e-mail's language. It holds for every invitation e-mail, the first chairman's included; the
  other login e-mails (a sign-in link, a changed password) stay in one language, the account's.
  The languages are those of the platform (`Locale`), not of the installation: a language added
  to the platform is added to every invitation of every installation.

#### The invitation queue (epic E13, task R4a)
Invitation e-mails go out through a queue in the database, so that a regular mailbox (which
limits how much it sends per hour) is paced and a failed send is tried again, also across
restarts and while the installation has no working e-mail.
- **What is queued:** every invitation e-mail of this section: `POST`, resend, the bulk send and
  "resend expired". The answer never waits for the mail server; it comes back with
  `delivery: "QUEUED"`, and the e-mail usually goes out within seconds. Outside the queue (sent
  at once, as before): the first-chairman command, which reports to the operator whether the
  mail went out, and the e-mails of `POST /auth/magic-link`. That one leaves an invitation whose
  e-mail is still queued to the queue, so a person never receives two different links.
- **The link is made when the e-mail goes out,** never earlier, and only the newest one works (as
  before; a resend voids the old link at once). The 7 days of an invitation start when its e-mail goes out: `expires_at` is set again
  then. An invitation that waits 7 days unsent expires like any other (`EXPIRED` with
  `delivery: "QUEUED"`) and leaves the queue; a resend puts it back.
- **Pacing:** at most `AUTH_INVITATION_MAILS_PER_HOUR` (default 30) invitation e-mails per
  installation in any hour (e-mails that went out, resends included, and the e-mails of epic E16,
  which go first); the rest wait their turn, oldest first.
- **Retries:** a send that the mail server refuses, that cannot reach it or that takes longer than
  30 seconds is tried again after 1, 5, 15 and 60 minutes, then every 3 hours. **After 8 such
  failures in a row the queue gives up** (owner decision 2026-11-22, about 14 hours of tries):
  the invitation stays `PENDING` with `delivery: "FAILED"`, shown to the chairman (and in the
  connection overview), until a resend, which starts the count again. A sign-in link request of
  that e-mail (`POST /auth/magic-link`) still sends it. **No working e-mail** at all (no e-mail
  plugin; demo mode without `AUTH_MAIL_IN_DEMO`) never counts toward giving up: the invitation
  waits and is tried again every hour, so it goes out once the e-mail works (section 3 of
  epic E13). A crash between the send and its record sends that e-mail again (at least once).
- **Nothing personal is logged:** the queue logs the invitation id, the attempt and the error
  code, never the address or the link (docs/OBSERVABILITY.md).

#### `POST /api/v1/auth/invitations` (signed in)
Request: the body of the table above, plus the optional `"locale": "en"`. Response
`201 InvitationView`.
- The answer is the same whether the e-mail has an account or not.
- The invitation e-mail holds a link valid 7 days, in the language of "The language of an
  invitation", sent through the queue.
- A new person registers through it. A person with an account signs in and accepts, so nobody is
  added to an apartment or given a role without their consent.

Errors:
- `403 FORBIDDEN`: not the chairman, or (for `TENANT`) not an owner of that apartment.
- `404 APARTMENT_NOT_FOUND`: no apartment with that number or id in the building.
- `409 TENANT_LIMIT_REACHED`: the apartment already has `MAX_TENANTS_PER_APARTMENT` (default 3)
  active tenants and pending tenant invitations together.
- `409 INVITATION_ALREADY_PENDING`: an invitation of this kind for this e-mail and target is
  already pending (from anyone); resend it instead. An expired one is replaced by the new one.
- `422 VALIDATION_ERROR`, also a `locale` that is not offered.
- `429 RATE_LIMITED`: 10 invitations and resends per inviter per hour.

**Demo mode:** the invitation is stored, but its e-mail goes out only with `AUTH_MAIL_IN_DEMO=true`
(without it, it stays `QUEUED`).

#### Bulk invitations of owners (epic E13, task R4a)
`POST /api/v1/auth/invitations/bulk/preview` and `POST /api/v1/auth/invitations/bulk`, the
chairman only (signed in with a Bearer token; anyone else `403 FORBIDDEN`). Both take the same
request and answer with the same report; the preview changes nothing.

Request `{"text": "..."}`: the list the chairman pasted, or the text of a file the client read.
It is parsed in memory and never stored, neither in the database nor in the file storage.
- **One row per line:** `apartment number; e-mail; language; kind`. The separator is `;` when the
  line has one, else a tab, else `,`. The language may be left out or empty, and its case is
  ignored (`EN` is `en`); empty cells at the end of a line (a spreadsheet export) are ignored.
  The kind (epic E14) is `APARTMENT`, `PARKING` or `GARAGE`, its case ignored, and may be left
  out or empty: an apartment, so a list without it keeps working (`1; a@example.org; ; PARKING`
  invites the owner of parking space `1`, `1; b@example.org` the owner of Apt. 1). The list stays
  positional, and a prefix in the number cell is never read as a kind, because a number may itself
  be `P-2`.
- Leading and trailing spaces of each cell are ignored, and so are empty lines, lines starting
  with `#`, a byte order mark and a first line that names the columns (its second cell is not an
  e-mail and contains `mail`). The number must match the number of an object of the row's kind
  exactly, as in `POST` (`14` is not `014`); one number under two kinds is two objects, not a
  duplicate. Each row of the report has `apartment_kind`, the kind it was looked up as (`null`
  for a row whose kind is not known).
- **Size:** at most 1 MB of UTF-8 and at most twice as many rows as the building has objects of
  every kind;
  otherwise `422 BULK_LIST_TOO_LONG` and nothing is read. A request body above 2 MB is refused
  before that (`413`, section 0), and a control character is `422 VALIDATION_ERROR`.

Response `200 BulkInvitationReport`:
```json
{
  "rows": [
    { "line": 2, "apartment_number": "14", "email": "owner@example.com", "locale": "et", "outcome": "READY" },
    { "line": 3, "apartment_number": "99", "email": "other@example.com", "locale": null, "outcome": "APARTMENT_NOT_FOUND" }
  ],
  "counts": { "READY": 1, "APARTMENT_NOT_FOUND": 1 },
  "limit_remaining": 118
}
```
- `rows` has every row that was read, in the order of the list, with its line number (from 1).
  `apartment_number`, `email` and `locale` are the cells as typed (the e-mail in canonical form
  when it is valid, the language in lower case); the chairman typed them, so they are shown in
  full.
- **`outcome`,** the first that applies:
  - `INVALID_ROW`: not two to four cells;
  - `INVALID_EMAIL`: not the basic shape of an address (below);
  - `INVALID_LOCALE`: a language that is not offered (see "The language of an invitation"),
    also a kind written in the third cell;
  - `INVALID_KIND`: a fourth cell that is not a kind (epic E14);
  - `APARTMENT_NOT_FOUND`: no object of that kind and number;
  - `DUPLICATE_IN_LIST`: the same e-mail and object on an earlier line (that one counts);
  - `ALREADY_PENDING`: an `OWNER` invitation of this e-mail and apartment is already pending,
    from anyone (as `409 INVITATION_ALREADY_PENDING`; an expired one is replaced);
  - `READY` in the preview, `INVITED` in the send.
  There is no outcome "already a member": the report never tells whether an e-mail has an
  account (an invitation to a member is accepted as usual and changes nothing, see `accept`).
- `counts` holds each outcome that occurs; `limit_remaining` is what the building limit (below)
  still allows: in the preview before the send, in the send after it.
- **The send** reads the list again and checks every row again (things may have changed since
  the preview), then creates an `OWNER` invitation for every `READY` row, all in one transaction,
  and queues their e-mails. Rows with another outcome are skipped and reported. When there are
  more `READY` rows than the building limit still allows, nothing is created:
  `429 RATE_LIMITED` with `Retry-After`.
- **The building limit:** the rows of bulk sends and the invitations of "resend expired" (and,
  with task R4c, confirmed join requests) count against one limit per building in any 24 hours,
  twice the number of objects of every kind (apartments, parking spaces and garages). Single invitations and resends keep their own limit of 10 per
  inviter per hour and do not count here.
- Errors: `403 FORBIDDEN`, `422 BULK_LIST_TOO_LONG`, `422 VALIDATION_ERROR`, `429 RATE_LIMITED`
  (the send only).

#### `POST /api/v1/auth/invitations/resend-expired` (epic E13, task R4a)
The chairman only (else `403 FORBIDDEN`). The `EXPIRED` `OWNER` and `STAFF` invitations of the
building are resent, oldest first: the old link stops working, the e-mail goes into the queue
with a new link, and the 7 days start again when it goes out. `TENANT` invitations are their
owners' (resend them one by one). They count against the building limit, and only as many are
resent as it still allows. Response `200 {"queued": 12, "left": 3}`: `left` expired ones wait for
the next call (`{"queued": 0, "left": 0}` when there was none). When the limit allows none of
them: `429 RATE_LIMITED` with `Retry-After` (when the oldest counted invitation ages out; a
building without apartments has a limit of 0 and gets `Retry-After: 86400`, so its expired
`STAFF` invitations are resent one by one).

#### `GET /api/v1/auth/invitations` (signed in)
`InvitationView` items, newest first.
- The chairman sees all of the building.
- An owner sees the `TENANT` invitations of the apartments they own.

#### `POST /api/v1/auth/invitations/{invitation_id}/resend` and `DELETE /api/v1/auth/invitations/{invitation_id}`
- **Who:** the chairman; for a `TENANT` invitation, also any owner of the apartment.
- **Resend:** a `PENDING` or `EXPIRED` invitation is queued again: its old link stops working at
  once (and a registration form opened through it), the e-mail goes out with a new link, and the
  7 days start again. An invitation whose e-mail is still queued stays queued and is tried again
  at once. Response
  `200 InvitationView`; the limit of `POST` applies. An expired
  `TENANT` invitation counts toward the tenant limit again (`409 TENANT_LIMIT_REACHED`).
- **Delete:** a `PENDING`, `EXPIRED` or `NO_LONGER_VALID` invitation, with its links: `204`.
- **Errors:**
  - an accepted invitation: `409 INVITATION_ACCEPTED`; to take access away, end the membership;
  - resending a `NO_LONGER_VALID` invitation: `409 INVITATION_NO_LONGER_VALID`; delete it instead;
  - unknown, or not visible to the caller: `404 INVITATION_NOT_FOUND`.

#### `POST /api/v1/auth/invitations/accept` (signed in)
An existing account accepts an invitation after `SIGN_IN_TO_ACCEPT` and an explicit "Accept"
click. Request `{"token": "..."}` (the invitation link's token).
- **Who:** the e-mail of the invitation must be the signed-in account's e-mail; otherwise
  `400 INVALID_LINK`, with no hint why.
- **What happens:** in one transaction the invitation is applied, marked accepted and its link
  used up. Response `200 {"applied": true}`, or `{"applied": false}` when there was nothing to
  change.
- **It never lowers anything:**
  - an account that already has an active membership in that apartment keeps it unchanged (an
    `OWNER` invited as `TENANT` stays `OWNER`), with one exception that raises: an `OWNER`
    invitation turns an active `TENANT` or `RESIDENT` membership of that apartment into `OWNER`
    (`can_vote = true`; the privacy mode stays), e.g. a tenant who bought the flat;
  - a `STAFF` invitation applies only to an account whose role is `USER`, except that a
    `CHAIRMAN` invitation raises any other role (so the recovery command of "First chairman" works
    for a board member); otherwise the role stays as it is (the chairman uses `PUT …/role`);
  - an ended membership in the same apartment is reopened, not duplicated.
- An invitation of another building, or one that no longer applies: `400 INVALID_LINK`.

### Residents, roles and closing accounts
#### `GET /api/v1/auth/apartments/{apartment_id}/residents` (owner of the apartment, chairman)
For the "My residents" page:
```json
{
  "residents": [ { "user_id": "uuid", "membership_id": "uuid", "relation_type": "TENANT", "display_label": "M. T. (Apt. 2)", "since": "...", "invited_email": "mari@example.com" } ],
  "pending_invitations": [ InvitationView ]
}
```
- `display_label` follows the person's own privacy mode for that apartment (section 0).
- `since`: when the membership started or was last reopened (`property_memberships.started_at`).
- `invited_email` is the e-mail the caller typed when inviting that person, if that invitation
  created or reopened this membership; otherwise `null`. Such an invitation is kept while its
  membership is active.
- No other e-mails and no phone numbers.
- Not an owner of the apartment and not the chairman: `403 FORBIDDEN`.

#### `DELETE /api/v1/auth/apartments/{apartment_id}/tenants/{user_id}` (owner of the apartment)
Ends that person's `TENANT` membership in the apartment (`ended_at`). `204`.
- Not a tenant there: `404 MEMBERSHIP_NOT_FOUND`.
- Not an owner of the apartment: `403 FORBIDDEN`.
- If it was the person's last active membership and they have no staff role, the account is
  closed 14 days later, not at once (epic E16, "The pause before erasure"); only that owner may
  restore the membership within those days.
- The end is written to the membership log (`ENDED`, reason `OTHER`).

#### `POST /api/v1/auth/apartments/{apartment_id}/tenants/{user_id}/replace` (owner of the apartment)
Request `{"email": "new.tenant@example.com"}`. In one transaction it ends that tenant's membership
as above and creates a `TENANT` invitation for the new e-mail. Response `201 InvitationView`.
Errors as in the two endpoints above; the tenant limit counts without the replaced tenant.

#### `GET /api/v1/auth/users` (chairman)
For the "People" page: every active person of the caller's building, with the ids the endpoints
below need.
```json
{
  "people": [
    {
      "user_id": "uuid", "is_me": false, "display_label": "Accountant", "building_role": "ACCOUNTANT",
      "invited_email": "accounts@example.com", "memberships": []
    },
    {
      "user_id": "uuid", "is_me": false, "display_label": "K. K.", "building_role": "USER", "invited_email": null,
      "memberships": [
        { "membership_id": "uuid", "apartment_id": "uuid", "apartment_number": "14", "relation_type": "OWNER", "display_label": "K. K. (Apt. 14)", "since": "...", "invited_email": "kati@example.com" }
      ]
    },
    {
      "user_id": "uuid", "is_me": false, "display_label": "Resident", "building_role": "USER", "invited_email": null,
      "memberships": [
        { "membership_id": "uuid", "apartment_id": "uuid", "apartment_number": "15", "relation_type": "OWNER", "display_label": "Ivan Petrov (Apt. 15)", "since": "...", "invited_email": null },
        { "membership_id": "uuid", "apartment_id": "uuid", "apartment_number": "21", "relation_type": "OWNER", "display_label": "Apt. 21", "since": "...", "invited_email": null }
      ]
    }
  ]
}
```
- **Who is listed:** every active account of the building, the caller included (`is_me`), each
  with its active memberships only (docs/ARCHITECTURE.md 4.3), `RESIDENT` ones included. An
  account without a membership and without a staff role is listed with `memberships: []`, so the
  chairman can close it (old data from before E7 can have one).
- **Order** (`property` sorts, since it knows the entrances):
  - accounts without a membership first, by role: `CHAIRMAN`, `BOARD`, `ACCOUNTANT`, then `USER`;
  - then the others by their first membership: entrance, apartment number in natural order (`2`,
    `10`, `14`, `14A`), relation (`OWNER`, `TENANT`, `RESIDENT`), `since`, `user_id`;
  - a person's memberships in the same order.
  - No paging: a building has at most a few hundred people.
- **Names follow the badge rules of section 0,** so the chairman sees no name a person did not
  agree to show: `display_label` of a membership is the badge with that apartment; the top-level
  `display_label` is the badge without an apartment context (the most private mode of the
  person's memberships). The chairman does see which memberships belong to one person, because
  roles and memberships are managed per person; each label still follows its own membership's
  mode. The same facts can already be joined by `user_id` from the residents endpoint.
- **`invited_email`**, the e-mail the caller typed when inviting, otherwise `null`. No other
  e-mails and no phone numbers.
  - on a membership: the rule of the residents endpoint above;
  - top-level: from the newest applied `STAFF` invitation for the person's current role that the
    caller typed, so staff without a flat (two accountants) can be told apart. Invitations typed
    by another or a former chairman, or by the first-chairman command, give `null`.
- `since`: when the membership started or was last reopened (`property_memberships.started_at`).
- Not the chairman: `403 FORBIDDEN`.

#### `DELETE /api/v1/auth/users/{user_id}/memberships/{membership_id}` (chairman)
Ends one `TENANT` or `RESIDENT` membership of a person of the building.
- `204`. If it was the person's last membership and they have no staff role, the account is
  closed 14 days later (epic E16, "The pause before erasure").
- **`409 FOUR_EYES_REQUIRED`** (epic E16, breaking): an `OWNER` membership ends only through an
  end request ("Ending owner access" below) or by the owner themselves.
- `404 MEMBERSHIP_NOT_FOUND`: not that person's active membership.
- `404 USER_NOT_FOUND`: unknown, closed or another building.
- The end is written to the membership log (`ENDED`, reason `OTHER`).

#### `PUT /api/v1/auth/users/{user_id}/role` (chairman)
Request `{"building_role": "BOARD"}` (`USER`, `BOARD`, `ACCOUNTANT`, `CHAIRMAN`). Response `200
{"user_id", "building_role", "account_closed": false}`.
- `409 LAST_CHAIRMAN`: it would leave the building without an active chairman. A handover is
  "give the other person `CHAIRMAN`, then lower your own role".
- Setting `USER` for a person without an active membership closes the account at once
  (`"account_closed": true`), as the account close below. The frontend asks for a confirmation
  first.
- `404 USER_NOT_FOUND`: unknown, closed or another building.
- Every change is written to the membership log (`ROLE_CHANGED`) and notifies nobody.

#### `DELETE /api/v1/auth/users/{user_id}` (chairman)
Closes an account at once (also the tool for a taken-over account and for an erasure request).
`204`; `404 USER_NOT_FOUND`; `409 LAST_CHAIRMAN`; **`409 FOUR_EYES_REQUIRED`** (epic E16,
breaking) while the account holds an active `OWNER` membership: end that owner access through an
end request first. Each membership it ends is written to the membership log
(`ACCOUNT_CLOSED`).

**Closing:**
- deactivates the account and ends all memberships;
- revokes all sessions and deletes the person's links, the invitations to their e-mail and their
  identities (passwords, later eID);
- removes the personal data: e-mail and phone become `null`, the name becomes "Former resident";
- notifications deletes the person's chat and device bindings, preferences and feed.

What stays:
- readings keep their apartment;
- forum posts keep a masked badge (section 0: a former member shows as the apartment only);
- the e-mail can be invited again later.

There is no endpoint to change an e-mail address; changing one's own e-mail comes later (E7 page,
scope).

### Ending owner access (epic E16)
Design: docs/epics/E16_OWNER_CHANGE.md. When an object changes hands, the old owner's access ends
without one person deciding alone and without a trace; the building is never told. It is a
safeguard on access in the app, not a legal register of ownership (E3 part B keeps its own).

**Words used below.**
- *Board members*: the active `CHAIRMAN` and `BOARD` accounts of the building.
- *Parties* of an object: anyone with an active membership in it (the subject included).
- *Absent* chairman: `core_users.last_active_at` older than 30 days (written at every sign-in and
  token refresh of a staff account, at most once a day); no value is *not* absent.
- *The pause*: 14 days between an end the subject did not make and the erasure of an account left
  empty by it.

**Reasons** (`reason_code`, codes only, never free text): `SALE`, `DEATH`,
`REPRESENTATIVE_CHANGE` (a company changes its representative: never a sale), `WRONG_PERSON`,
`OTHER`.

**Who may act on an object's owner access:**
- *Propose*: a chairman who is not a party. A board member only when every active chairman is a
  party or absent. A chairman who is a party only when the building has no other active board
  member (the log marks `actor_is_party`).
- *Confirm or reject*: a board member who is neither the proposer nor a party. When nobody else
  qualifies (a board of one, or every other board member is a party or absent), the proposer
  confirms after 14 days, and only after e-mail 1 went out (or the subject has no e-mail address).
  An absent chairman who comes back may still confirm.
- *Cancel*: the proposer, while pending.
- Eligibility is decided at the moment of the action, under the people lock.

#### `POST /api/v1/auth/me/memberships/{membership_id}/end` (signed in, fresh sign-in)
One's own end ("I no longer have this object"), for any relation; the normal path after a sale.
Request `{"reason_code": "SALE"}` (`SALE`, `REPRESENTATIVE_CHANGE` or `OTHER`). Response `200
{"account_closed": false}`.
- Needs a sign-in within the last 10 minutes (`403 REAUTHENTICATION_REQUIRED`, as the password
  change); the demo header is refused (`401 NOT_AUTHENTICATED`).
- Ends the membership at once, supersedes a pending end request of it, drops the pending `OWNER`
  invitations to the caller's e-mail for that object, and writes `ENDED`.
- If it was the caller's last membership and they have no staff role, the account is closed at
  once (`"account_closed": true`); the client warns first.
- `404 MEMBERSHIP_NOT_FOUND`: not the caller's active membership.

#### `GET /api/v1/auth/apartments/{apartment_id}/memberships` (a board member who may propose)
The object's active memberships, to pick whose owner access to end:
`{"memberships": [{"membership_id", "user_id", "relation_type", "since", "display_label",
"pending_request_id"}]}`, ordered `OWNER`, `TENANT`, `RESIDENT`, then `since`. `display_label`
follows the badge rules of section 0 (masked); no e-mails, no phones.
- `403 FORBIDDEN`: not a board member. `403 PROPOSER_NOT_ALLOWED`: a board member while a
  chairman may propose. `403 ACTOR_IS_PARTY`: the caller is a party and not allowed as such.

#### `POST /api/v1/auth/memberships/{membership_id}/end-requests` (a proposer)
Request `{"reason_code": "SALE"}`. Response `201 EndRequestView` (below). Writes `END_PROPOSED`
and makes e-mail 1 due to the subject.
- The membership must be an active `OWNER` one; a `TENANT` or `RESIDENT` membership is ended
  directly by the chairman (`409 NOT_OWNER_ACCESS`).
- `409 END_REQUEST_PENDING`: the membership already has a pending request (one per membership,
  also when two board members propose at once).
- `403 FORBIDDEN`, `403 PROPOSER_NOT_ALLOWED`, `403 ACTOR_IS_PARTY` as above; `404
  MEMBERSHIP_NOT_FOUND`.

#### `GET /api/v1/auth/end-requests?status=PENDING&limit=50&offset=0` (a board member)
`{"requests": [EndRequestView], "total": 3}`, newest first; `status` optional (`PENDING`,
`CONFIRMED`, `REJECTED`, `CANCELLED`, `SUPERSEDED`, `RESTORED`); `limit` 1..200 (default 50),
`offset` 0..100000.
```json
{
  "request_id": "uuid", "membership_id": "uuid", "apartment_id": "uuid", "apartment_label": "Apt. 14",
  "subject_label": "K. K. (Apt. 14)", "reason_code": "SALE", "status": "PENDING",
  "proposed_by": "Mari Tamm", "proposed_by_is_party": false, "proposed_at": "2026-12-04T10:00:00Z",
  "decided_by": null, "decided_at": null,
  "self_confirmable_from": "2026-12-18T10:00:00Z",
  "can_confirm": false, "can_reject": true, "can_cancel": false,
  "mails": {"proposed": "SENT", "confirmed": "NOT_DUE"}
}
```
- `subject_label`: the badge rules (masked). `proposed_by`, `decided_by`: the full names of the
  acting board members, for the board only (AGENTS.md, the board exception of epic E16), by the
  rule of the membership log: a board member who acted as a party, or who has left the board
  since, shows by role (`"Board"`, `"Chairman"`, ...) instead.
- `self_confirmable_from`: when the proposer may confirm alone if nobody else can; `null` while
  another board member can confirm.
- `mails`: `NOT_DUE` (not queued yet), `SENDING` (queued, not tried yet, or waiting for a working
  e-mail), `SENT`, `RETRYING` (an attempt did not get it out), `NO_ADDRESS`.
- `403 FORBIDDEN`: not a board member.

#### `POST /api/v1/auth/end-requests/{request_id}/confirm`, `/reject`, `/cancel` (a board member)
Response `200 EndRequestView`.
- *Confirm*: the membership ends at once (`END_CONFIRMED`), the pending `OWNER` invitations to the
  subject for that object are dropped, e-mail 2 is due, and an account left empty gets the pause.
  The request must still match the membership period it was made for (the same start and
  relation): otherwise `409 END_REQUEST_STALE` and nothing changes.
- *Reject* writes `END_REJECTED`; *cancel* (the proposer) writes `END_CANCELLED`. Neither tells the
  subject.
- *Who confirms* (task 017, security review RT-04): a board member who is neither the proposer nor
  a party, **who held the board role before the request was proposed**, and **only once e-mail 1
  went out** (or the subject has no address): the person hears of it before anyone can end their
  access. A role given after the proposal (by a role change or an accepted staff invitation) never
  confirms it, and does not count as a second board member either: a chairman alone with such a
  member waits like a board of one. Every change of a board role is told to the whole board
  (section 6, `BOARD_ROLE_CHANGED`).
- `409 NOT_CONFIRMABLE_YET`: before e-mail 1 went out, or the proposer confirming while another
  board member could, or before `self_confirmable_from`. `403 BOARD_ROLE_TOO_RECENT`: the caller
  got the board role after the proposal. `403 ACTOR_IS_PARTY`, `403 FORBIDDEN`, `404
  END_REQUEST_NOT_FOUND`, `409 END_REQUEST_STALE` (not pending any more).

#### `POST /api/v1/auth/memberships/{membership_id}/undo-invitation` (the chairman who invited)
Undoes a mistaken invitation (an owner invited to the wrong object). Response `200
{"account_close_due_at": "..." | null}`. Allowed alone to the chairman whose invitation (or
confirmed paper join code) created or reopened this membership, within 72 hours of that `OPENED`
or `REOPENED` log row; never for a membership raised from tenant to owner (`RAISED`). It ends the
membership with reason `WRONG_PERSON` (`ENDED`), e-mail 2 goes to the subject, and the pause
applies. `409 UNDO_WINDOW_PASSED`, `409 NOT_UNDOABLE` (raised, or changed since), `403 FORBIDDEN`,
`404 MEMBERSHIP_NOT_FOUND`.

#### The pause before erasure, restore and corrections
- **The pause:** every end the subject did not make (a confirmed request, the chairman ending a
  tenant or resident, an owner ending their tenant, the undo) ends access at once; if the account
  is left with no membership and no staff role, `core_users.close_due_at` is set 14 days later and
  the clean-up erases it then (as "Closing" above) unless a restore or a new membership came first.
  The chairman's account close is never paused.
- **`POST /api/v1/auth/memberships/{membership_id}/restore`:** within 14 days of an end someone
  else made (also when the account stayed open), the membership comes back with its original start
  and privacy mode (`RESTORED`; the request, if any, becomes `RESTORED`). One's own end is never
  restored: the person gave the access up (a new invitation instead). Who: a proposer under the
  rules above, alone, never the person concerned (a party although no longer a member); an owner's
  end of their own tenant is restored only by that owner while they still own the object. Restored
  owner access sends e-mail 3 to the object's other owners. `200 {"membership_id": "uuid"}`; `409
  RESTORE_WINDOW_PASSED`, `409 NOT_RESTORABLE` (active, ended by the person themselves, or the
  account was erased), `403 ACTOR_IS_PARTY`, `403 FORBIDDEN`, `404 MEMBERSHIP_NOT_FOUND`.
- **`POST /api/v1/auth/membership-log/{log_id}/corrections`:** a wrong reason of an end, corrected
  by a new log row (`CORRECTED`, pointing at the row), never by editing it. Request
  `{"reason_code": "DEATH"}`. While the subject's account exists, one board member who is not a
  party corrects it (`200`). After the account was erased it needs a second person: `202` with a
  pending correction that another board member (not the proposer, not a party) confirms with
  `POST /api/v1/auth/membership-log/corrections/{correction_id}/confirm` (or rejects with
  `/reject`); the board finds them with `GET
  /api/v1/auth/membership-log/corrections?status=PENDING` (`{"corrections": [{"correction_id",
  "log_id", "reason_code", "status"}]}`).
  `403 ACTOR_IS_PARTY`, `403 FORBIDDEN`, `404 LOG_ENTRY_NOT_FOUND` (also an unknown correction),
  `409 NOT_CORRECTABLE` (not an end row), `409 END_REQUEST_STALE` (deciding a correction that is no
  longer pending).

#### `GET /api/v1/auth/membership-log?apartment_id=&limit=50&offset=0` (a board member)
The log, newest first, paginated (`limit` 1..200, default 50; `offset` 0..100000), optionally
for one object:
```json
{
  "entries": [
    {"log_id": "uuid", "created_at": "...", "action": "END_CONFIRMED", "apartment_id": "uuid",
     "apartment_label": "Apt. 14", "relation_type": "OWNER", "subject_label": "Apt. 14",
     "actor": "Mari Tamm", "actor_is_party": false, "reason_code": "SALE", "building_role": null,
     "end_request_id": "uuid", "corrects_log_id": null}
  ],
  "total": 120
}
```
- Actions: `OPENED`, `REOPENED`, `RAISED`, `ENDED`, `END_PROPOSED`, `END_CONFIRMED`,
  `END_REJECTED`, `END_CANCELLED`, `ACCOUNT_CLOSED`, `RESTORED`, `CORRECTED`, `ROLE_CHANGED`
  (`apartment_*` and `relation_type` `null`, `building_role` the new role).
- `subject_label` by the badge rules (masked; a former resident shows as the object only);
  `actor`: the full name of a board member, the role label ("Owner", "Resident") for anyone else,
  `null` for the system (the clean-up).
- The accountant and residents never read it (`403 FORBIDDEN`).

#### E-mails of epic E16 (sent by the invitation queue under its pacing, retried, never switched off)
No names of board members and no reason in any of them; in the person's language (section 7,
"The language of an invitation" rules for the account).
1. **Proposed** (to the subject): "The board proposed ending your owner
   access to Apt. 14 in the app. It takes effect when it is confirmed (in a board of one, not before
   <date>). If you still have this object, tell the board now."
2. **Ended** (to the subject, at a confirmation or an undo): "Your owner access to Apt. 14 in the
   app has ended. If this is a mistake, tell the board by <date>." When the account is left empty
   it adds "Your account will be closed on <date>."
3. **Owner added** (to each other active owner of the object): "A new owner was added to Apt. 14 in
   the app. If you no longer have this object, end your owner access in your profile." Without
   names.
The queue retries a failed send (after 1, 5, 15 and 60 minutes, then every 3 hours) while the
address exists; demo mode and a missing e-mail plugin wait, as for invitations. Logs carry the
request id and the attempt only.

### The connection overview (epic E13, task R4b)
Which apartments have someone in the app, for the chairman who brings the building in. The
chairman only (signed in with a Bearer token; anyone else `403 FORBIDDEN`). It shows no names and
no e-mails: only counts, statuses and dates.

#### `GET /api/v1/auth/connections?status=NOT_INVITED&limit=50&offset=0`
Response `200 ConnectionOverview`:
```json
{
  "summary": { "apartments": 60, "connected": 34, "by_status": { "CONNECTED": 34, "INVITED": 12, "NOT_INVITED": 14 }, "by_kind": { "APARTMENT": { "objects": 48, "connected": 30 }, "PARKING": { "objects": 12, "connected": 4 }, "GARAGE": { "objects": 0, "connected": 0 } } },
  "matching": 14,
  "items": [
    { "apartment_id": "uuid", "apartment_number": "14", "apartment_kind": "APARTMENT", "entrance": 2, "status": "NOT_INVITED", "owners": 0, "tenants": 0, "on_paper": false, "last_invited_at": null, "invitation_delivery": null }
  ]
}
```
- **One item per apartment,** in the order of the apartment list (entrance, then the natural order
  of the numbers). `owners` and `tenants` count the active `OWNER` and `TENANT` memberships
  of active accounts (family members are not counted).
- **`status`,** the first that applies:
  - `CONNECTED`: an active owner;
  - `JOIN_REQUEST`: a join request waits for the chairman (R4c);
  - `INVITED`: an `OWNER` invitation is pending;
  - `CODE_ISSUED`: an unused, unexpired join code (R4c);
  - `TENANT_ONLY`: only tenants are active, so nobody there can invite or vote;
  - `PAPER`: marked by the chairman as worked on paper (below);
  - `EXPIRED`: the newest of the `OWNER` invitations and join codes of the apartment ran out
    unused (until the clean-up deletes it, 30 days after it expired, docs/SCHEMA.md 7; then
    `NOT_INVITED`); a cancelled code does not count;
  - `NOT_INVITED`: none of these (also after an invitation was deleted, a membership ended, or a
    join request was rejected or expired).
- **`last_invited_at`:** the latest time an e-mail of any `OWNER` invitation of the apartment went
  out (an invitation whose first e-mail is still queued counts with the time it was created) or a
  join code of it was issued (`null`: none). **`invitation_delivery`:** of the pending `OWNER` invitation, if
  there is one: `QUEUED` while its e-mail waits in the queue, else `SENT`; `null` without one. So
  invitations that could not be sent yet are visible.
- **`on_paper`:** the chairman's mark; it stays when the apartment connects later, but
  `CONNECTED`, `INVITED` and `TENANT_ONLY` come first.
- **`summary`** counts every object of the building, whatever the filter: `apartments` (objects
  of every kind), the number `connected`, `by_status` with each status that occurs, and
  `by_kind` (epic E14) with `objects` and `connected` for every kind (zeros for a kind the
  building has none of). **`matching`** is the number of
  items the filter selects, for paging.
- **Filters:** `status` (optional; one status). `limit` 1..500 (default 50), `offset` 0..100000.
- Errors: `403 FORBIDDEN`, `422 VALIDATION_ERROR`.

#### `PUT /api/v1/auth/connections/{apartment_id}/paper`
The chairman marks an apartment as worked on paper (the chairman or the accountant enters its
readings), or takes the mark away. Request `{"on_paper": true}`. Response `200` with the item of
that apartment, as in the list. Errors: `403 FORBIDDEN`, `404 APARTMENT_NOT_FOUND` (not in the
caller's building), `422 VALIDATION_ERROR`.

### Join codes on paper (epic E13, task R4c)
For apartments whose owners' e-mails the chairman does not have: a code on a printed sheet lets a
person ask to join; the chairman confirms each request before an ordinary `OWNER` invitation goes
out by e-mail, so the rule "only the mailbox owner holds an invitation link" stays (docs/epics/
E13_ROLLOUT.md section 6). **In demo mode every endpoint of this section answers
`404 NOT_FOUND`,** like an unknown route (before the sign-in is checked); only a body that is not
JSON at all is refused earlier, by the framework, with `422 VALIDATION_ERROR`.

**The code:** 10 characters of Crockford's Base32 (`0-9` and `A-Z` without `I`, `L`, `O`, `U`),
about 50 bits, shown in groups as `K7QF-M3TX-9R`. Input is normalised: case, hyphens and spaces
are ignored, and `I`/`L` are read as `1`, `O` as `0`. A code is valid `AUTH_JOIN_CODE_DAYS`
(default 30) days and can be used once. The server keeps only a keyed hash (like every link of
this section), so a code is shown only in the answer that issued it; rotating `AUTH_HASH_SECRET`
voids every code. The code and the request's data never reach logs or spans; the field is always
named `join_code`, which the scrubber redacts like `email` and `phone`.

#### `POST /api/v1/auth/join-codes` (the chairman)
Request `{"apartment_ids": ["uuid", ...]}`, or `{"apartment_ids": null}` for the default: every
apartment without an active owner and with nothing pending (no pending `OWNER` invitation, no
unused code, no join request waiting). At most as many ids as the building has apartments.
Response `201` with `Cache-Control: no-store`:
```json
{
  "association_name": "KÜ Sõpruse 12",
  "join_url": "https://kyu.example.ee/join",
  "codes": [
    { "code_id": "uuid", "apartment_id": "uuid", "apartment_number": "14", "join_code": "K7QF-M3TX-9R", "expires_at": "..." }
  ]
}
```
- One new code per apartment; an apartment may hold several unused codes (co-owners). Issuing
  never touches other codes or pending requests. A lost sheet is "replaced" by cancelling its code
  and issuing a new one.
- **The printed sheet** is made by the client from this answer, never by the server or a
  third-party service (the QR code too): the association's name, the site's address, the
  object named by its kind and number (`apartment_kind`: "garage 12", never "apartment 12" for a
  garage), the code, a QR code of `<join_url>#code=<join_code>` (after `#`, so the code
  never reaches a server log) and short instructions in the default language, English optional.
- Errors: `403 FORBIDDEN`, `404 APARTMENT_NOT_FOUND` (an id not in the building; nothing is
  issued), `422 VALIDATION_ERROR` (an empty list, more ids than apartments, a repeated id).

#### `GET /api/v1/auth/join-codes` and `DELETE /api/v1/auth/join-codes/{code_id}` (the chairman)
- **List:** the unused, unexpired codes of the building, newest first, without the code itself:
  `[{"code_id", "apartment_id", "apartment_number", "created_at", "expires_at"}]`.
- **Cancel:** an unused code stops working at once: `204`. A used, expired, cancelled or unknown
  code: `404 JOIN_CODE_NOT_FOUND`.

#### `GET /api/v1/auth/join/privacy-notice?locale=et` (no sign-in)
What the join page links to before it asks for personal data. Response
`200 {"custom_url": null, "locale": "et", "text": "..."}`:
- `custom_url`: the association's own notice, when the chairman set the building setting
  `auth.privacy_notice_url` (section 9); the page then links there and `text` is `null`.
- Otherwise `text` is the platform's **template** notice (Markdown) in `locale` (`et` or `en`;
  any other value gets `en`), with the association's name filled in (its
  Markdown characters escaped with a backslash). It is a template that the
  association reviews before it uses it, not legal advice. It names the object of the code as an
  apartment, a parking space or a garage (epic E14), for every kind alike.

#### `POST /api/v1/auth/join/lookup` (no sign-in)
Step 1 of the join page. Request `{"join_code": "K7QF-M3TX-9R"}`. Response
`200 {"association_name": "KÜ Sõpruse 12", "apartment_number": "14", "apartment_kind": "APARTMENT", "country_code": "EE"}`, for
the person to confirm; `country_code` (the building's, ISO 3166-1 alpha-2) is the default country
of the phone field in step 2. A wrong, used, expired or cancelled code: `400 INVALID_JOIN_CODE`, one answer for all of
them. Nothing is changed.

#### `POST /api/v1/auth/join` (no sign-in)
Step 2. Request:
```json
{ "join_code": "K7QF-M3TX-9R", "full_name": "Mari Tamm", "phone": "+372 5555 1234", "email": "mari@example.com", "locale": "et" }
```
- The page says plainly that these personal data are needed so that the chairman can confirm
  the person, links the privacy notice above, and says they are deleted after the decision.
- The code is checked again and used up in the same transaction as the request is stored, so it
  works once. Response `202 {"accepted": true}`, the same whether the e-mail has an account or not.
  **Nothing is sent to the e-mail before the chairman confirms,** so the form cannot be used to
  send mail to anyone.
- `full_name` 1..200 characters on one line, `phone` a phone number with the country code
  (section 0, "Phone numbers"; stored in E.164 form), `email` an e-mail address, `locale`
  optional (`et`, `ru` or `en`; the language of the page).
- The chairmen of the building get the notification `JOIN_REQUEST_SUBMITTED` (in the app and by
  e-mail by default, section 6) with the apartment number only, no personal data.
- Errors: `400 INVALID_JOIN_CODE`, `422 VALIDATION_ERROR`, `429 RATE_LIMITED`.

**Limits of the two public steps:** together at most 20 per IP address per hour (an IPv6 address
counts by its /64), like the redeem limit of e-mail links: `429 RATE_LIMITED` with `Retry-After`.
There is no limit per building that would block, because any visitor could use it up for every
owner; many waiting requests only raise a warning in the logs (docs/OBSERVABILITY.md). Every
failure of a code answers the same and after the same work (one lookup by a hash; a text that
cannot be a code is looked up as a code that never exists).

#### Join requests: `GET /api/v1/auth/join-requests`, `POST …/{request_id}/confirm`, `POST …/{request_id}/reject` (the chairman)
- **List** (`Cache-Control: no-store`): the waiting requests of the building, oldest first:
  `[{"request_id", "apartment_id", "apartment_number", "full_name", "phone", "email", "locale", "created_at"}]`,
  `phone` in E.164 form.
  **The chairman sees what the person typed in full** (owner decision, an exception to the masking
  of personal data listed in AGENTS.md), and only until the decision. The client shows the hint:
  "a name alone is not enough: confirm when the phone matches your list of members, or call the
  owner at the number from your own list".
- **Confirm:** an ordinary `OWNER` invitation of that e-mail and apartment, by the confirming
  chairman (who becomes its inviter and so sees that e-mail like any e-mail they typed), queued
  like every invitation. Its language is the request's `locale` when that is the instance default
  or `en`, else the default. When an `OWNER` invitation of that e-mail and apartment is already
  pending, that one is resent instead: it keeps its inviter, and its language becomes the
  request's by the same rule. It counts against the building limit of bulk invitations (twice the
  number of apartments per 24 hours): `429 RATE_LIMITED`, and the request keeps waiting. Response
  `200 InvitationView`.
- **Reject:** `204`. Nothing is sent.
- **Later** is no action: the request keeps waiting, at most 30 days.
- After a decision the request is deleted with its full name, phone and e-mail (a confirmed one
  keeps only the e-mail in its invitation). **A record of each decision without personal data
  stays:** see below. An undecided request is deleted after 30 days with the outcome `EXPIRED`
  (the hourly clean-up of this module).
- A wrong confirmation is undone by ending that membership (`DELETE …/memberships/…`).
- Errors: `403 FORBIDDEN`, `404 JOIN_REQUEST_NOT_FOUND` (decided, expired or unknown),
  `429 RATE_LIMITED` (confirm only).

#### `GET /api/v1/auth/join-decisions?limit=50&offset=0` (the chairman and the board)
What was decided, newest first, so the board can see what one person did alone:
`[{"apartment_id", "apartment_number", "outcome", "decided_by_user_id", "decided_at"}]`.
`outcome` is `CONFIRMED`, `REJECTED` or `EXPIRED` (then `decided_by_user_id` is `null`). No name,
phone or e-mail. `limit` 1..100, `offset` 0..100000. Anyone else: `403 FORBIDDEN`.

### First chairman of a new installation
An operator command, not an endpoint: `uv run python -m src.modules.auth create-chairman --email
chair@example.com`, or `--email -` to read the address from the first line of standard input
(an installer passes it that way, so the address shows in no process list or shell history).
`--json` and the exit codes: docs/CONTRACT.md section 5; the address is never printed back.
- It creates a `STAFF` invitation with `CHAIRMAN` on behalf of the system, sends it, and prints
  the invitation id.
- **When it refuses:** the building already has an active chairman, unless `--force` is given
  (recovery when the only chairman lost their mailbox: the new chairman then lowers or closes the
  old account).
- **No mail:** when mail cannot go out (no e-mail plugin, or demo mode without
  `AUTH_MAIL_IN_DEMO`), it warns. With `--print-link`, it prints the invitation link to the
  operator's terminal instead, and to nowhere else.
- **A failed send:** it says `invitation e-mail sent` only when the mail server accepted the
  e-mail; when the server refuses it or cannot be reached, it warns `the invitation e-mail could not
  be sent` (the invitation stays valid; `--print-link` shows the link). The exit code is 0 either
  way, because the invitation exists.

### A test e-mail to the chairman (epic E17 H9)
An operator command, not an endpoint: `uv run python -m src.modules.auth test-mail`. It sends one
short e-mail (texts `test_mail.*` of `src/modules/auth/messages.csv`, in each recipient's
language) to every active chairman of the building, and to nobody else: there is no option for
another address, so the command cannot be used to send mail to anyone. It checks the e-mail
settings of an installation end to end.
- **Output and exit codes** (docs/CONTRACT.md section 5): `test e-mail sent to <n> chairman(s)`
  and 0; no active chairman with an e-mail address: 1; one of the e-mails was refused, or the mail
  server cannot be reached: 3 (the reason is in the log, never the address); no e-mail plugin, or
  demo mode without `AUTH_MAIL_IN_DEMO`: 4. Result with `--json`: `{"chairmen", "sent"}`.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 400 | `INVALID_LINK` (new status), `INVALID_JOIN_CODE` |
| 401 | `INVALID_CREDENTIALS`, `SESSION_EXPIRED`, `INVALID_TOKEN` |
| 403 | `CSRF_CHECK_FAILED`, `REAUTHENTICATION_REQUIRED`, `FORBIDDEN` |
| 404 | `SESSION_NOT_FOUND`, `INVITATION_NOT_FOUND`, `APARTMENT_NOT_FOUND`, `MEMBERSHIP_NOT_FOUND`, `USER_NOT_FOUND`, `JOIN_CODE_NOT_FOUND`, `JOIN_REQUEST_NOT_FOUND`, `NOT_FOUND` (join codes in demo mode) |
| 409 | `EMAIL_ALREADY_REGISTERED` (registration only), `TENANT_LIMIT_REACHED`, `INVITATION_ALREADY_PENDING`, `INVITATION_ACCEPTED`, `INVITATION_NO_LONGER_VALID`, `LAST_CHAIRMAN` |
| 422 | `VALIDATION_ERROR`, `PASSWORD_TOO_WEAK`, `BULK_LIST_TOO_LONG` |
| 429 | `RATE_LIMITED` |

## 8. Polls (`governance`), epic E3 part A

The board asks the residents or the owners questions; everyone sees totals only. Design and owner
decisions: docs/epics/E3_GOVERNANCE_VOTING.md section 3. Results: `GET /polls/{id}/results`
(task V2); opening a poll notifies everyone who may answer (`POLL_OPENED`, section 6).
Every endpoint needs a signed-in user;
"the board" is `CHAIRMAN` or `BOARD`.

### Poll object (`PollView`)
```json
{
  "id": "uuid",
  "kind": "INFORMATIVE",
  "title": "Spring clean-up",
  "description": "We meet in the yard at 10:00.",
  "status": "OPEN",
  "target_scope": "ALL_BUILDING",
  "target_entrance": null,
  "target_apartment_ids": null,
  "target_kinds": null,
  "eligibility": "RESIDENTS",
  "unit": "APARTMENT",
  "closes_at": "2026-11-12T21:59:59Z",
  "opened_at": "2026-11-05T09:00:00Z",
  "closed_at": null,
  "cancelled_at": null,
  "created_at": "2026-11-05T08:30:00Z",
  "questions": [
    {
      "id": "uuid", "position": 1, "text": "Which Saturday suits you?",
      "answer_mode": "MULTIPLE_CHOICE", "value_type": "DATE", "required": true,
      "min_choices": 1, "max_choices": 2, "min_value": null, "max_value": null,
      "options": [
        {"id": "uuid", "position": 1, "value": "2026-04-12"},
        {"id": "uuid", "position": 2, "value": "2026-04-19"}
      ]
    }
  ],
  "can_answer": true,
  "answerable_apartment_ids": ["uuid"],
  "results_available": false,
  "my_ballots": [
    {"apartment_id": "uuid", "answers": [{"question_id": "uuid", "option_ids": ["uuid"], "value": null}], "updated_at": "2026-11-05T10:00:00Z"}
  ]
}
```
- `kind`: `INFORMATIVE` only (official decisions come later). `status`: `DRAFT`, `OPEN`,
  `CLOSED`, `CANCELLED`. An open poll whose `closes_at` has passed is `CLOSED` (with `closed_at`
  `null`); one the board closed early has `closed_at`.
- Target fields as for posts (section 4): `ALL_BUILDING` (the apartments), `ALL_OBJECTS` (every
  object), `KINDS` with `target_kinds`, `ENTRANCE` with `target_entrance`, or `APARTMENT_LIST`
  with `target_apartment_ids`. The electorate fixed when the poll opens holds the objects of the
  target only: a tenant of Apt. 1 who also rents a parking space answers a whole-building poll
  for Apt. 1 only, and a tenant of a parking space alone is neither offered it nor notified. A
  poll every owner must answer, also of garages without an apartment, is addressed to
  `ALL_OBJECTS`.
- `eligibility`: `RESIDENTS` (every active member of a targeted object) or `OWNERS` (active
  owners only); with unit `PERSON` a person counts once, even with an apartment and a garage. `unit`: `APARTMENT` (one answer per apartment) or `PERSON` (one per person).
- **Questions:** `answer_mode` is `SINGLE_CHOICE`, `MULTIPLE_CHOICE` or `OWN_VALUE`; `value_type`
  is `TEXT`, `NUMBER` or `DATE`. Option values and own values are strings: text as written, a
  number as a decimal string (`"2"`, `"2.5"`, no exponent), a date as `YYYY-MM-DD`. Render numbers
  and dates in the reader's language. `min_choices` / `max_choices` only for `MULTIPLE_CHOICE`;
  `min_value` / `max_value` (optional bounds, same format as the values) only for `OWN_VALUE` with
  `NUMBER` or `DATE`.
- `can_answer`: the poll is open and the caller may answer now. `answerable_apartment_ids`: for
  unit `APARTMENT`, the apartments the caller may answer for (several when the caller lives in
  more than one targeted apartment); empty for unit `PERSON`.
- `my_ballots`: the current answers of the caller's units: for unit `APARTMENT` one per
  answerable apartment that has answered, whoever in the apartment answered (never who); for unit
  `PERSON` the caller's own. `value` is set for `OWN_VALUE` questions, `option_ids` for choices.
- `results_available`: whether `GET .../results` answers for the caller now: the board once the
  poll is open, everyone else after it closed; never for a draft or a cancelled poll.
- Never in a payload: who created the poll, who answered, how another unit answered.

### Who sees a poll
- The board: every poll of the building, drafts included.
- Everyone else: an open, closed or cancelled poll whose target includes one of their objects
  (also when not eligible: a tenant sees an owners-only poll with `can_answer: false`). Drafts,
  other polls and other buildings: `404 POLL_NOT_FOUND`.

### `GET /api/v1/governance/polls?status=OPEN&limit=50&offset=0`
The polls the caller sees (`PollView` without `questions` and `my_ballots`, with
`results_available`, plus `answered`:
whether every unit the caller may answer for has answered; `false` when there is none and
for a cancelled poll, which also has `can_answer: false` and no
`answerable_apartment_ids`). Open polls first, by `closes_at`;
then the others, newest `opened_at` (drafts: newest `created_at`) first. `status` filters
(optional); `limit` 1..100, `offset` 0..100000.

### `GET /api/v1/governance/polls/{poll_id}`
The full `PollView`. `404 POLL_NOT_FOUND` when not visible.

### `POST /api/v1/governance/polls` (board)
Creates a draft. Response `201` with the `PollView`.
```json
{
  "title": "Spring clean-up",
  "description": "We meet in the yard at 10:00.",
  "target_scope": "ALL_BUILDING",
  "eligibility": "RESIDENTS",
  "unit": "APARTMENT",
  "closes_at": "2026-11-12T21:59:59Z",
  "questions": [
    {"text": "Which Saturday suits you?", "answer_mode": "MULTIPLE_CHOICE", "value_type": "DATE",
     "required": true, "min_choices": 1, "max_choices": 2,
     "options": ["2026-04-12", "2026-04-19"]},
    {"text": "Anything else?", "answer_mode": "OWN_VALUE", "value_type": "TEXT", "required": false}
  ]
}
```
- `title` 1..255, `description` 0..5000 characters (optional), question `text` 1..500, an option
  1..200; 1..20 questions; choice questions 2..20 options, all different and valid for the
  `value_type`; `OWN_VALUE` questions take no options. Unknown fields are rejected.
- `MULTIPLE_CHOICE`: `1 <= min_choices <= max_choices <= number of options` (defaults 1 and the
  number of options). Bounds: `min_value <= max_value`.
- `closes_at` can be anything in a draft; it is checked when the poll opens. Deadlines are
  stored and returned in UTC, whatever offset was sent.
- Text options are compared exactly: "Yes" and "yes" are two different options.
- Target rules as for posts (`422 INVALID_TARGET`).
- Validation errors: `422 VALIDATION_ERROR`.

### `PUT /api/v1/governance/polls/{poll_id}` (board)
Replaces a draft with the same body; questions and options get new ids. `409 POLL_NOT_DRAFT`
otherwise.

### `DELETE /api/v1/governance/polls/{poll_id}` (board)
Deletes a draft. `204`; `409 POLL_NOT_DRAFT` otherwise (cancel an open poll instead).

### `POST /api/v1/governance/polls/{poll_id}/open` (board)
Opens a draft and fixes its electorate (docs/epics/E3_GOVERNANCE_VOTING.md 3.3): for unit
`APARTMENT`, the targeted apartments with at least one eligible member; for unit `PERSON`, the
eligible people. Response: the `PollView`.
- `409 POLL_NOT_DRAFT`; `422 INVALID_DEADLINE` when `closes_at` is not in the future or more
  than a year away;
  `422 POLL_HAS_NO_ELECTORATE` when nobody could answer.
- From now on questions never change.

### `POST /api/v1/governance/polls/{poll_id}/close` and `.../cancel` (board)
Close early, or cancel, an open poll. Response: the `PollView`. `409 POLL_NOT_OPEN` (also after
`closes_at`). A cancelled poll stays visible; its answers are never shown.

### `PATCH /api/v1/governance/polls/{poll_id}` (board)
`{"closes_at": "..."}`: extends an open poll. The new time must be later than the current
`closes_at` and at most a year from now, else `422 INVALID_DEADLINE`. `409 POLL_NOT_OPEN`.

### `PUT /api/v1/governance/polls/{poll_id}/ballot`
Answers, or replaces the caller's unit's answer; the last answer counts. Response: the
`PollView`.
```json
{
  "apartment_id": "uuid",
  "answers": [
    {"question_id": "uuid", "option_ids": ["uuid", "uuid"]},
    {"question_id": "uuid", "value": "Bring gloves"}
  ]
}
```
- `apartment_id`: for unit `APARTMENT`, the object answered for; may be omitted when
  `answerable_apartment_ids` has exactly one, or several of which exactly one is of kind
  `APARTMENT` (then that one); otherwise `422 VALIDATION_ERROR`. Not taken for unit `PERSON`.
- Every required question is answered; optional ones may be left out. Choices give `option_ids`
  (exactly one for `SINGLE_CHOICE`, between `min_choices` and `max_choices` for
  `MULTIPLE_CHOICE`); `OWN_VALUE` gives `value` (text 1..2000 characters, a number or a date
  within the bounds).
- Errors: `404 POLL_NOT_FOUND`; `409 POLL_NOT_OPEN`; `403 NOT_ELIGIBLE` (not allowed to answer,
  or not for that apartment); `422 INVALID_ANSWER` with `question_id` and `reason`
  (`REQUIRED`, `UNKNOWN_QUESTION`, `UNKNOWN_OPTION`, `CHOICES`, `VALUE`, `OUT_OF_RANGE`,
  `DUPLICATE`); `422 VALIDATION_ERROR`.
- Every version is kept (history for official decisions later) and never shown; the same
  person sending the same answers again changes nothing and adds no version (another member of
  the apartment confirming them does add one).
- One person changes a ballot at most 10 times in 24 hours (`BALLOT_CHANGES_PER_POLL_PER_DAY`,
  section 0 "All limits"; the first answer is no change): the next change is `429 RATE_LIMITED` with
  `reason: BALLOT_CHANGES` and `retry_after_seconds`. Sending the same answers again is never
  refused.
- `answers` in `my_ballots` follow the order of the questions, and `option_ids` the order of the
  options.

### `GET /api/v1/governance/polls/{poll_id}/results`
Totals of a poll (task V2): the board at any time after opening (live while the poll is open),
everyone else who sees the poll after it closed (a tenant also for an owners-only poll). The
totals of a closed poll never change: they are computed at the first read after closing and kept
(backend task 018).
```json
{
  "poll_id": "uuid",
  "status": "CLOSED",
  "unit": "APARTMENT",
  "participation": {"answered": 12, "electorate": 30},
  "questions": [
    {
      "question_id": "uuid", "answered": 11,
      "options": [{"option_id": "uuid", "count": 7}, {"option_id": "uuid", "count": 6}],
      "number": null, "dates": null, "texts": null
    },
    {
      "question_id": "uuid", "answered": 9,
      "options": null,
      "number": {"min": "1", "max": "4", "average": "2.333333"}, "dates": null, "texts": null
    },
    {
      "question_id": "uuid", "answered": 3,
      "options": null, "number": null, "dates": null,
      "texts": [{"value": "Bring gloves", "count": 2}, {"value": "Not before 10", "count": 1}]
    }
  ]
}
```
- `participation`: `answered` units (apartments or people with a current answer; a ballot that
  left every optional question out counts too) of the `electorate` (the units of the snapshot
  taken at opening). Every unit counts 1 in part A.
- Per question, in question order, `answered` is the number of units that answered it (optional
  questions can be left out), and at most one of the following is set by the question's kind;
  the others are `null`:
  - choice questions: `options`, every option in option order with the units that chose it (with
    `MULTIPLE_CHOICE` the counts add up to more than `answered`);
  - `OWN_VALUE` with `NUMBER`: `number` with `min`, `max` and `average` as decimal strings
    (`average` rounded half-even to at most 6 decimals); `null` while nobody answered;
  - `OWN_VALUE` with `DATE`: `dates`, each answered date with its count, by date;
  - `OWN_VALUE` with `TEXT`: `texts`, for the board only: each distinct text with its count, in
    alphabetical order (never the answer order), without authors. Everyone else gets `null` and
    sees `answered` only.
- Never returned: who answered, how a unit answered, the answer times.
- Errors: `404 POLL_NOT_FOUND` (not visible, as for `GET` of the poll); `409 RESULTS_NOT_AVAILABLE`
  with `status` for a draft, a cancelled poll (its answers are never shown), and an open poll
  for a caller who is not on the board.

### Domain events
Stored durably with the request (docs/ARCHITECTURE.md 2), ids only:
- `PollOpened`: `poll_id`, `building_id`, `opened_by_user_id`; drives `POLL_OPENED` (section 6).

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 403 | `FORBIDDEN` (board endpoints), `NOT_ELIGIBLE` |
| 404 | `POLL_NOT_FOUND` |
| 409 | `POLL_NOT_DRAFT`, `POLL_NOT_OPEN`, `RESULTS_NOT_AVAILABLE` |
| 422 | `VALIDATION_ERROR`, `INVALID_TARGET`, `INVALID_DEADLINE`, `POLL_HAS_NO_ELECTORATE`, `INVALID_ANSWER` |

## 9. Building settings (`core`), epic E9

Settings of the association that the chairman changes in the app (task I0,
docs/epics/E9_ISSUE_TRACKER.md section 2a). Each setting belongs to a module, which declares it
with a type, a default and bounds; until the chairman changes it, its value is the default.
Every endpoint needs a signed-in user of the building.

### Setting object (`SettingView`)
```json
{
  "key": "issues.reports_per_apartment_per_day",
  "type": "INTEGER",
  "value": 3,
  "default": 3,
  "minimum": 1,
  "maximum": 20,
  "is_default": true,
  "updated_at": null
}
```
- `type`: `INTEGER` (a JSON integer between `minimum` and `maximum`) or `BOOLEAN` (`true` /
  `false`; `minimum` and `maximum` are `null`).
- `is_default`: the chairman never set it (or reset it); `value` equals `default` then.
  `updated_at`: the last change, `null` while it is the default.
- The key names the module (`issues.`); the frontend picks the label and the help text by key.
  Never in a payload: who changed a setting.

| Key | Type | Default | Bounds | What it does |
| :--- | :--- | :--- | :--- | :--- |
| `issues.reports_per_apartment_per_day` | `INTEGER` | 3 | 1..20 | Issue reports one apartment may file in 24 hours (epic E9) |
| `issues.urgent_enabled` | `BOOLEAN` | `false` | | Residents may mark an issue report urgent |
| `issues.urgent_per_apartment_per_day` | `INTEGER` | 1 | 1..5 | Urgent reports one apartment may file in 24 hours |
| `maintenance.overdue_reminder_days` | `INTEGER` | 7 | 1..30 | Days between the reminders of an overdue maintenance task (epic E10) |
| `chat.enabled` | `BOOLEAN` | `false` | | The building chat of section 14 is on; turning it off hides its messages at once (deleted within a minute) |
| `auth.privacy_notice_url` | `URL` | `""` | | The association's own privacy notice, linked by the join page instead of the platform's template (section 7, epic E13 R4c) |
| `translation.enabled` | `BOOLEAN` | `false` | | Residents may translate posts, comments, issue reports and polls into the language of their interface (section 15, epic E15); the texts are sent to the server's AI provider |

### `GET /api/v1/settings` (chairman and board)
`{"settings": [SettingView, ...]}`, every declared setting, ordered by `key`. Anyone else:
`403 FORBIDDEN`.

### `PUT /api/v1/settings` (chairman)
Changes some settings at once and returns the same body as `GET`.
```json
{"values": {"issues.urgent_enabled": true, "issues.reports_per_apartment_per_day": null}}
```
- `values`: 1..50 keys. A value of the setting's type sets it; `null` resets it to the default.
- **Types:** `INTEGER` (with `minimum` and `maximum`), `BOOLEAN`, and `URL` (since epic E13 R4c:
  an `https://` address of at most 500 characters without spaces, or `""` for none; its
  `minimum` and `maximum` are `null`). The only `URL` setting is `auth.privacy_notice_url`: the
  association's own privacy notice, linked by the join page instead of the platform's template
  (section 7, "Join codes on paper").
- All or nothing: one invalid entry changes nothing. `422 VALIDATION_ERROR` with entries in
  `errors` whose `loc` starts with `["body", "values", "<key>"]`: a value that is neither an
  integer, a boolean, a string nor `null` (`3.0`, a list) is refused by the request check first
  (one or more entries for that key); then an unknown key, a value of another type (`1` for a
  `BOOLEAN`, `true` or `"3"` for an `INTEGER`, a number for a `URL`), a number out of bounds or an
  address that is not a valid `https://` one, one entry each.
- Setting the current value again changes nothing (no log entry); while a setting is not set,
  its default is its current value.
- Every change is logged (old value, new value, who, when; docs/SCHEMA.md section 9). The board
  and everyone else: `403 FORBIDDEN`.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 403 | `FORBIDDEN` |
| 422 | `VALIDATION_ERROR` |

## 10. Issue tracker (`issues`), epic E9

Problems in common areas (entrance, stairs, basement, roof, yard) reported once and visible to the
whole building. Design and owner decisions: docs/epics/E9_ISSUE_TRACKER.md. Task I1 (this
section) covers reporting, the list, "+1" and who sees what; task I2 the board's work (statuses,
duplicates, the action log), in the same section; task I3 the notifications (section 6).
Every endpoint needs a signed-in user.

### Who sees the tracker
- Every active user whose memberships give shared access (`GET /property/me` `shared_access`: an
  owner of any object, any member of an apartment; not a tenant of a parking space or a garage
  only), the chairman and the board, by their role. An accountant (or anyone else) without such a
  membership: `403 FORBIDDEN` on every endpoint.
- Seen: every open issue, and ended ones (`RESOLVED`, `DUPLICATE`, `DECLINED`) for 30 days after
  `ended_at`. A `WITHDRAWN` issue only by its reporter and the board, in lists also for 30 days;
  by its link (`GET /issues/{id}`) they open it at any age. The board also lists older ended
  issues with `include_old=true`, and opens any issue of the building by its link.
- Not visible (another building, too old, withdrawn by someone else): `404 ISSUE_NOT_FOUND`.

### Issue object (`IssueView`)
```json
{
  "id": "uuid",
  "category": "LIGHTING",
  "entrance": 2,
  "place": "3rd floor landing",
  "title": "No light on the stairs",
  "description": "The lamp flickers and went out yesterday evening.",
  "status": "REPORTED",
  "urgent": false,
  "duplicate_of": null,
  "followers": 3,
  "i_reported": false,
  "i_follow": true,
  "can_edit": false,
  "can_follow": true,
  "created_at": "2026-11-08T18:00:00Z",
  "updated_at": "2026-11-08T18:00:00Z",
  "ended_at": null,
  "timeline": [{"status": "REPORTED", "at": "2026-11-08T18:00:00Z"}],
  "reporter": null,
  "photos": [
    {"id": "uuid", "width": 1920, "height": 1440, "created_at": "2026-11-08T18:01:00Z", "mine": false, "can_delete": false}
  ],
  "can_add_photo": false,
  "photos_delete_at": null
}
```
- `category`: `LIGHTING`, `DOORS_AND_LOCKS`, `LIFT`, `HEATING`, `WATER_AND_SEWAGE`, `ELECTRICITY`,
  `CLEANING`, `WASTE`, `YARD`, `ROOF_AND_FACADE`, `OTHER` (more may be added; show an unknown one
  as "Other").
- `entrance`: an entrance of the building, or `null` for the yard, the roof or the whole building.
  `place`: where exactly, 1..200 characters.
- `status`: `REPORTED`, `IN_PROGRESS`, `WAITING_FOR_CONTRACTOR` (open), `RESOLVED`, `DUPLICATE`,
  `DECLINED`, `WITHDRAWN` (ended, with `ended_at`). `duplicate_of`: the original's id for
  `DUPLICATE`, else `null`.
- `followers`: the reporter plus everyone who pressed "+1"; never who. `i_reported`, `i_follow`:
  about the caller.
- `can_edit`: the caller is the reporter and the issue is `REPORTED` (fix the text, withdraw).
  `can_follow`: the issue is open and the caller does not follow it yet.
- `timeline`: every status with its time, oldest first: `{"status", "at", "action",
  "changed_by"}`. For the chairman and the board it is the action log: `action` is `STATUS`, or
  `URGENT_CLEARED` when the board cleared the urgent flag (such entries keep the current
  `status`), and `changed_by` the privacy badge of section 0 without an apartment context (a
  resident who reported shows `role_badge` `RESIDENT`, also an owner). For everyone else
  `action` is always `STATUS`, `changed_by` is `null`, and `URGENT_CLEARED` entries are left
  out.
- `reporter`: `null` for everyone except the chairman and the board, who get
  `{"badge": AuthorBadge, "apartment_id": "uuid" | null}`. The badge is the privacy badge of
  section 0 (the reporter's mode in that apartment), never a raw name or contacts;
  `apartment_id` links to the apartment's card and thread (epic E8).
- `photos` (task I4 / E11 F2): at most 3, oldest first; `width`/`height` of the display size.
  `mine`: the caller uploaded it; `can_delete`: the caller may delete it (below). Who uploaded a
  photo is never in a payload. `can_add_photo`: the caller may upload one now (the reporter or the
  board, the issue is open, fewer than 3 photos, and uploads are switched on: never in a demo
  without uploads). `photos_delete_at`: when the photos of a `RESOLVED` issue will be deleted
  (`ended_at` + 30 days), else `null` (also when it has no photos); show it so nobody is
  surprised (see "Retention").
- Never in a payload: who reported (except `reporter` for the board), who follows, who uploaded a
  photo.

### `GET /api/v1/issues/form`
What the report form needs: `{"urgent_enabled": false, "apartment_ids": ["uuid"], "entrances": [1, 2]}`.
`urgent_enabled` is the chairman's setting `issues.urgent_enabled` (section 9); `apartment_ids`
the caller's objects in the building that open the tracker (not a rented parking space or garage;
choose one when there are several); `entrances` the
building's entrances (parking spaces and garages have none).

### `POST /api/v1/issues`
Reports an issue; `201` with the `IssueView`. The reporter follows it from the start.
```json
{
  "category": "LIGHTING",
  "entrance": 2,
  "place": "3rd floor landing",
  "title": "No light on the stairs",
  "description": "The lamp flickers and went out yesterday evening.",
  "urgent": false,
  "apartment_id": "uuid"
}
```
- `title` 1..120, `description` 0..2000 (optional), `place` 1..200 characters; free-text rules of
  section 4. `urgent` (default `false`) only while `issues.urgent_enabled` is on, else
  `422 VALIDATION_ERROR` (`loc` `["body", "urgent"]`).
- `apartment_id`: the object the report comes from, one of `GET /issues/form` `apartment_ids`.
  May be omitted (or `null`) when the caller has exactly one such object, or several of which exactly one is of kind `APARTMENT` (then that one);
  required otherwise (`422 VALIDATION_ERROR`); must be the caller's own, else
  `422 INVALID_AUTHOR_APARTMENT`. The chairman and the board report without an
  apartment when they send `"apartment_id": null` explicitly (or have none); then the report
  counts for no apartment.
- `entrance`: one of `GET /issues/form` `entrances`, or `null`. Another number from 1 up:
  `422 INVALID_LOCATION`; 0 or less: `422 VALIDATION_ERROR` (the field's minimum is 1).
- **Limits per apartment:** at most `issues.reports_per_apartment_per_day` reports from the same
  apartment in the last 24 hours (whoever in it filed them; withdrawn ones count), of them at
  most `issues.urgent_per_apartment_per_day` urgent. Over a limit: `429 RATE_LIMITED` with
  `retry_after_seconds` and a `Retry-After` header (when the oldest report in the window is 24
  hours old). The chairman and the board are never limited (their reports still count for the
  apartment).
- A problem inside a flat does not belong here: the form says to write to the board instead
  (section 4, `APARTMENT_THREAD`).

### `GET /api/v1/issues?status=OPEN&category=LIGHTING&entrance=2&include_old=false&limit=50&offset=0`
The issues the caller sees as `IssueView` without `description` and `timeline`. Open ones first
(newest first), then ended ones (newest `ended_at` first). Filters (optional): `status` (`OPEN`,
`ENDED` or one status), `category`, `entrance` (a number; `0` = without an entrance),
`include_old` (the board only; ended issues of any age and withdrawn ones). `limit` 1..100,
`offset` 0..100000.

### `GET /api/v1/issues/{issue_id}`
The full `IssueView`. `404 ISSUE_NOT_FOUND` when not visible.

### `PATCH /api/v1/issues/{issue_id}` (the reporter)
Fixes the text while the issue is `REPORTED`: any of `category`, `entrance`, `place`, `title`,
`description` (same rules as the report; `urgent` and the apartment cannot change). Only the
fields given change; `null` clears `entrance` and `description`, and is refused for `category`,
`place` and `title` (`422 VALIDATION_ERROR`). An empty body changes nothing. Returns the
`IssueView`. `409 ISSUE_NOT_EDITABLE` once the board moved it on; anyone but the reporter:
`403 FORBIDDEN`.

### `POST /api/v1/issues/{issue_id}/withdraw` (the reporter)
Takes the issue back while it is `REPORTED`: status `WITHDRAWN`, seen from then on by the reporter
and the board only. Returns the `IssueView`. `409 ISSUE_NOT_EDITABLE` otherwise; anyone but the
reporter: `403 FORBIDDEN`.

### `PUT /api/v1/issues/{issue_id}/follow` and `DELETE .../follow`
"+1 / I see it too", and taking it back. Both return the `IssueView` and are idempotent. `PUT`
on an ended issue: `409 ISSUE_ENDED`; `DELETE` always works (the reporter may stop following
too, and follow again later).

### `POST /api/v1/issues/{issue_id}/status` (chairman and board)
The board's work (task I2): `{"status": "IN_PROGRESS"}`, or `{"status": "DUPLICATE",
"duplicate_of": "uuid"}`. Returns the `IssueView`; every change is a timeline entry with who made
it.
- `status`: `IN_PROGRESS`, `WAITING_FOR_CONTRACTOR`, `RESOLVED`, `DUPLICATE` or `DECLINED`.
  `REPORTED` and `WITHDRAWN` belong to the reporter and are refused (`422 VALIDATION_ERROR`).
- From an open status: any of them. From `RESOLVED`, `DUPLICATE` or `DECLINED`: only
  `IN_PROGRESS` (reopen), within 30 days of `ended_at`; reopening clears `ended_at` and
  `duplicate_of`. A `WITHDRAWN` issue never changes. Otherwise `409 INVALID_ISSUE_TRANSITION`
  with `status`. The current status again changes nothing (no entry).
- `DECLINED`: not a common-area issue, or not the association's to fix (e.g. inside a flat: write
  to the apartment, section 4).
- `DUPLICATE` needs `duplicate_of` (and nothing else takes it, `422 VALIDATION_ERROR`): another
  issue of the building that residents still see (open, or ended within 30 days) and that is not
  itself `DUPLICATE` or `WITHDRAWN`, else `422 INVALID_DUPLICATE`. Every follower of the
  duplicate becomes a follower of the original (once); they keep following the duplicate too.
  An original that is still `REPORTED` moves to `IN_PROGRESS` (an entry by the same board
  member), so its reporter can no longer rewrite or withdraw what others now follow. The
  transition is checked first: a refused or repeated change never looks at the original.
- Anyone else: `403 FORBIDDEN` (`404 ISSUE_NOT_FOUND` when they do not see the issue at all).

### `POST /api/v1/issues/{issue_id}/urgent/clear` (chairman and board)
Clears the urgent flag (a false alarm); returns the `IssueView`. Logged as an `URGENT_CLEARED`
entry. The report still counts as urgent for the apartment's urgent limit. Already not urgent:
changes nothing. On an ended issue: `409 ISSUE_ENDED`.

### Photos of an issue (task I4, epic E11 task F2)
Upload rules, limits and errors shared by every upload: section 12.

**`POST /api/v1/issues/{issue_id}/photos`** with the photo as the body
(`Content-Type: image/jpeg`, `Content-Length`, at most 4,000,000 bytes, at most 2560 px on either
edge) and optionally `Idempotency-Key`. Answers the stored `IssuePhoto` (an element of `photos`):
`201`, or `200` for a repeat with the same key.
- Who: the reporter and the chairman or the board, while the issue is open (`409 ISSUE_ENDED`
  after); anyone else who sees it `403 FORBIDDEN`; not visible `404 ISSUE_NOT_FOUND`.
- At most 3 photos per issue: `409 PHOTO_LIMIT_REACHED` (a deleted photo frees its place).
- The photo is re-encoded (orientation applied, location and every other metadata removed) and
  stored as WebP in two sizes.

**`GET /api/v1/issues/{issue_id}/photos/{photo_id}?variant=display|thumb`**: the image
(`image/webp`; `thumb` at most 320 px for lists, `display` at most 1920 px; default `display`) to
everyone who sees the issue, with the headers of section 12. Unknown, deleted, of another issue,
or its file is missing on the server: `404 PHOTO_NOT_FOUND`.

**`DELETE /api/v1/issues/{issue_id}/photos/{photo_id}`**: `204`. The one who uploaded it while the
issue is open, the chairman and the board at any time; anyone else `403 FORBIDDEN`. The photo
disappears at once and is erased from the server after 14 days.

**Retention** (owner decision 2026-11-13: photos are working material, not an archive, and many
add little information):
- While the issue is open, its photos are kept.
- `RESOLVED`: deleted 30 days after the issue was resolved (`photos_delete_at`), to save space;
  reopening the issue within those 30 days keeps them again.
- `DUPLICATE`, `DECLINED`, `WITHDRAWN`: deleted at once with the status change; reopening the
  issue later does not bring them back.
- There is no setting. In demo mode a photo is deleted after about a day at the latest
  (`photos_delete_at` does not show that).

### Domain events
Stored durably with the request (docs/ARCHITECTURE.md 2), ids and codes only (task I3):
- `IssueReported`: `issue_id`, `building_id`, `reporter_user_id`, `urgent`; drives
  `ISSUE_REPORTED` / `ISSUE_URGENT` (section 6).
- `IssueStatusChanged`: `issue_id`, `building_id`, `change_id` (the timeline entry),
  `changed_by_user_id`, `status`; drives `ISSUE_STATUS_CHANGED` (not for `DUPLICATE`, see
  `IssueMerged`).
- `IssueMerged`: `issue_id` (the duplicate), `original_id`, `building_id`, `change_id`,
  `changed_by_user_id`; drives the merge notice.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 400 | `UPLOAD_INTERRUPTED` (photos, section 12) |
| 403 | `FORBIDDEN`, `UPLOADS_DISABLED` |
| 404 | `ISSUE_NOT_FOUND`, `PHOTO_NOT_FOUND` |
| 408 | `UPLOAD_TIMEOUT` (photos, section 12) |
| 409 | `ISSUE_NOT_EDITABLE`, `ISSUE_ENDED`, `INVALID_ISSUE_TRANSITION`, `PHOTO_LIMIT_REACHED`, `IDEMPOTENCY_KEY_REUSED`, `UPLOAD_REMOVED` |
| 411, 413, 415 | `LENGTH_REQUIRED`, `FILE_TOO_LARGE`, `UNSUPPORTED_MEDIA_TYPE` (photos, section 12) |
| 422 | `VALIDATION_ERROR`, `INVALID_AUTHOR_APARTMENT`, `INVALID_LOCATION`, `INVALID_DUPLICATE`, `INVALID_IMAGE`, `IMAGE_TOO_LARGE` |
| 429 | `RATE_LIMITED` |
| 507 | `STORAGE_QUOTA_EXCEEDED`, `STORAGE_LOW_DISK` (photos, section 12) |

## 11. Maintenance calendar and log (`maintenance`), epic E10

Recurring maintenance of the building: the board enters tasks ("inspect the fire extinguishers
every 12 months"), marks each occurrence done or skipped, and keeps a log. Design and owner
decisions: docs/epics/E10_MAINTENANCE_CALENDAR.md. Task M1 (this section) covers the tasks, the
occurrences and the log; publishing reminders and notices follows in task M2, notifications in
M3. Every endpoint needs a signed-in user. The chairman and the board use every endpoint; the
accountant reads the log only (`GET /log`); anyone else gets `403 FORBIDDEN`. Another building's
task: `404 MAINTENANCE_TASK_NOT_FOUND`. Dates are calendar dates (`YYYY-MM-DD`) in the instance
time zone (`INSTANCE_TIMEZONE`).

### Task object (`TaskView`)
```json
{
  "id": "uuid",
  "title": "Inspect the fire extinguishers",
  "instructions": "Basement and every landing. The key is in the board's box.",
  "period_unit": "MONTH",
  "period_count": 12,
  "lead_days": 14,
  "anchor_date": "2027-04-15",
  "status": "ACTIVE",
  "notice": {
    "title": "Fire extinguishers are inspected",
    "body": "The service company checks every extinguisher on the stairs.",
    "category": "MAINTENANCE",
    "target_scope": "ALL_BUILDING",
    "target_entrance": null,
    "target_apartment_ids": null,
    "target_kinds": null,
    "comments_enabled": false
  },
  "current": {
    "occurrence_id": "uuid",
    "due_date": "2027-04-15",
    "publish_on": "2027-04-01",
    "state": "UPCOMING",
    "published_at": null,
    "board_post_id": null,
    "notice_post_id": null,
    "notice_failed": false,
    "reminder_count": 0
  },
  "last_closed_on": null,
  "created_at": "2026-11-08T10:00:00Z",
  "updated_at": "2026-11-08T10:00:00Z",
  "archived_at": null
}
```
- `period_unit`: `DAY` (`period_count` 7..3650), `MONTH` (1..120) or `YEAR` (1..10). Every
  occurrence is counted from `anchor_date` and keeps the rhythm's day of the month: monthly from
  31 January gives 28 (or 29) February, then 31 March; yearly from 29 February gives 28 February
  in common years.
- `lead_days`: 0..90 and shorter than the period (DAY: the count; MONTH: 28 x the count; YEAR:
  365 x the count). Reminders and the notice go out `lead_days` before the due date (task M2).
- `instructions`: the board's internal notes (0..4000 characters); never shown to residents.
- `notice`: an official notice for residents published with each occurrence (task M2), or
  `null`. `title` 1..255, `body` 1..9500 (the calendar adds the planned date), `category` a post
  category (default `MAINTENANCE`),
  the target fields as for posts (section 4), `comments_enabled` (default `false`).
- `status`: `ACTIVE`, `PAUSED` or `ARCHIVED`.
- `current`: the open occurrence (`null` once archived). `publish_on` is `due_date - lead_days`.
  `state`: `UPCOMING` (before `publish_on`), `DUE` (from `publish_on` up to the due date),
  `OVERDUE` (after the due date), `PAUSED` (the task is paused).
- `last_closed_on`: the date the last occurrence was done or skipped, or `null`.
- Publishing (task M2): `published_at` when the board topic went out, `board_post_id` (open it in
  the board's micro-forum), `notice_post_id` (the residents' notice, or `null`), `notice_failed`
  (`true` when the notice could not be published because its target is no longer valid),
  `reminder_count` (overdue reminders so far).

### Publishing (task M2)
A background job, every 10 minutes between 09:00 and 21:00 local time:
- From `publish_on` on (also later, after a downtime: "due and not published yet", never "due
  today"), for an active task it publishes once per occurrence:
  - a **board topic** (`BOARD_TOPIC`, `origin` `MAINTENANCE`): "Maintenance: {title}, due
    {date}" (or "overdue since {date}" when published late), with the task's instructions, in the
    instance language (`DEFAULT_LOCALE`), comments on;
  - an **official notice** for a task with a `notice`: the board's title and text as written,
    plus a line with the planned date, to its target, `origin` `MAINTENANCE`. A target that is no
    longer valid: the notice is not published, `notice_failed` becomes `true`, and the board
    topic says so; it is never retried, but a publication again after the date moved tries anew
  (and clears `notice_failed` when it succeeds).
- While the occurrence is overdue: the day after the due date (or at once when it was published
  late), then every `maintenance.overdue_reminder_days` days (section 9), a comment on the same
  board topic, "Still not done: overdue since {date} (reminder {n})". A board topic deleted
  meanwhile is published again. Residents never get reminders.
- Done or skipped: the board topic gets a closing comment ("Done on {date}" / "Skipped this time:
  {note}").
- **The author** is a current board member: the task's creator if still the chairman or on the
  board, else the chairman, else a board member; without one the job waits.
- A paused or archived task publishes nothing. Moving the due date of a published occurrence
  (`PATCH ... next_due_date`) keeps its posts and adds a comment "Moved to {date}" to the board
  topic. When the new date is beyond the lead time again, the occurrence is published once more
  at its new `publish_on`: a comment "Due on {date}" on the same topic, a new notice for
  residents with the new date, and the board's notification; otherwise the reminders start the
  day after the new date.
- `notice_failed` is never retried for that occurrence; a corrected `notice` target applies from
  the next one.
- The board topic follows the rules of the micro-forum (section 4): it notifies nobody; the
  board's notification is `MAINTENANCE_DUE` (section 6, task M3).


### `GET /api/v1/maintenance/tasks?status=ACTIVE&state=OVERDUE&limit=50&offset=0`
The building's tasks as `TaskView`. Without `status`: active and paused tasks. Ordered by the
current due date (archived ones: newest `archived_at` first). `state` filters by the current
occurrence's state; `limit` 1..100, `offset` 0..100000.

### `POST /api/v1/maintenance/tasks`
Creates a task; `201` with the `TaskView`.
```json
{
  "title": "Inspect the fire extinguishers",
  "instructions": "Basement and every landing.",
  "period_unit": "MONTH",
  "period_count": 12,
  "lead_days": 14,
  "first_due_date": "2027-04-15",
  "notice": null
}
```
- `first_due_date` becomes the anchor and the first occurrence. It may be up to 366 days in the
  past (the task is then overdue at once) and at most 10 years ahead, else `422 VALIDATION_ERROR`.
- A notice target that does not fit the building (an unknown entrance or apartment, or a kind
  the building has no object of): `422 INVALID_TARGET` (with `unknown_apartment_ids` or
  `unknown_kinds`, as for posts). A stored target checked again when an occurrence is published
  (an object removed since, a kind the building no longer has) leaves that notice failed
  (`notice_failed`). Other problems: `422 VALIDATION_ERROR` (unknown fields are rejected).

### `GET /api/v1/maintenance/tasks/{task_id}`
The `TaskView`.

### `PATCH /api/v1/maintenance/tasks/{task_id}`
Changes any of `title`, `instructions`, `lead_days`, `notice` (an object replaces it, `null`
removes it), `period_unit` with `period_count` (both together), and `next_due_date`. Returns the
`TaskView`. `null` is refused (`422 VALIDATION_ERROR`) for every field except `notice` and
`instructions`; a field sent with its current value changes nothing.
- A new period continues from the current due date, which becomes the anchor; the rhythm keeps
  its day of the month (a task of the 31st stays on the 31st).
- `next_due_date` moves the open occurrence (same bounds as `first_due_date`) and becomes the
  anchor with its day. Send `occurrence_id` (the shown `current.occurrence_id`) with it: if
  someone closed that occurrence meanwhile, `409 OCCURRENCE_CLOSED` with
  `current_occurrence_id` instead of moving the next one.
- An archived task: `409 TASK_ARCHIVED`.

### `POST /api/v1/maintenance/tasks/{task_id}/pause`, `.../resume` and `.../archive`
- `pause`: `ACTIVE` -> `PAUSED` (nothing is published while paused). `resume`: `PAUSED` ->
  `ACTIVE`, optionally with `{"next_due_date": "...", "occurrence_id": "..."}`. `archive`: an active or paused task ->
  `ARCHIVED` for good; its open occurrence is cancelled; the log stays.
- Any other state: `409 INVALID_TASK_TRANSITION` with `status`. Returns the `TaskView`.

### `POST /api/v1/maintenance/tasks/{task_id}/done` and `.../skip`
Closes the open occurrence and opens the next one; `201` with `{"entry": LogEntryView,
"task": TaskView}`.
```json
{"occurrence_id": "uuid", "done_on": "2027-04-20", "note": "All 14 checked.", "cost": "145.00"}
```
- `done`: `done_on` not in the future, at most 366 days before the planned date and not before
  the task's last closed occurrence; `note` 0..1000;
  `cost` optional, a decimal string with up to 2 decimals (`"145"`, `"145.50"`), 0 or more.
- `skip`: `{"occurrence_id": "uuid", "note": "The roof is being replaced"}`; `note` is required
  (1..1000); the skip date is today.
- The next due date keeps the planned rhythm: the first date of the schedule after both the
  planned date and `done_on` (a task done very late does not leave missed dates behind; one done
  early keeps its rhythm).
- `occurrence_id` must be the task's open occurrence, else `409 OCCURRENCE_CLOSED` with
  `current_occurrence_id` (someone else closed it meanwhile). An archived task:
  `409 TASK_ARCHIVED`. A paused task may be marked done or skipped.

### Log entry object (`LogEntryView`)
```json
{
  "id": "uuid",
  "task_id": "uuid",
  "task_title": "Inspect the fire extinguishers",
  "kind": "DONE",
  "planned_date": "2027-04-15",
  "closed_on": "2027-04-20",
  "note": "All 14 checked.",
  "cost": "145.00",
  "recorded_by": {"display_label": "Oleg Sidorov", "role_badge": "BOARD"},
  "recorded_at": "2027-04-20T15:00:00Z",
  "updated_at": "2027-04-20T15:00:00Z",
  "updated_by": null
}
```
- `kind`: `DONE` or `SKIPPED`. `cost`: a decimal string with 2 decimals, or `null` (always `null`
  for `SKIPPED`).
- `recorded_by` / `updated_by`: who wrote or last changed the entry, by full name (the board acts
  publicly for the association, as in the board's micro-forum, section 4).

### `GET /api/v1/maintenance/log?task_id=&from=2027-01-01&to=2027-12-31&limit=50&offset=0`
The chairman, the board and the accountant. Entries newest `closed_on` first; `from` / `to` filter
`closed_on` (inclusive).

### `PATCH /api/v1/maintenance/log/{entry_id}` (chairman and board)
Changes `note` and `cost` (`cost` on a `SKIPPED` entry: `422 VALIDATION_ERROR`); `closed_on` never
changes, because the schedule depends on it. `404 LOG_ENTRY_NOT_FOUND`.

### `GET /api/v1/maintenance/report?year=2027` (chairman, board and accountant)
The year of the log for the general meeting (issue #132), by `closed_on` (the local date the
occurrence was closed); `year` 2000..2100, required:
```json
{
  "year": 2027,
  "done_count": 14,
  "skipped_count": 2,
  "total_cost": "1240.00",
  "tasks": [
    {"task_id": "uuid", "task_title": "Inspect the fire extinguishers", "done_count": 2, "skipped_count": 0, "total_cost": "180.00"}
  ]
}
```
- `tasks`: every task with at least one entry in that year (also paused or archived ones), by
  title. Counts of `DONE` and `SKIPPED` entries; `total_cost` the exact sum of their costs as a
  decimal string with 2 decimals (`"0.00"` when none has a cost). A year without entries gives
  zeros and an empty list.
- Anyone else: `403 FORBIDDEN`.

### `GET /api/v1/maintenance/report/export-csv?year=2027` (chairman, board and accountant)
The entries of that year as a CSV attachment `maintenance-log-2027.csv` (UTF-8 with a BOM, CRLF,
comma), oldest `closed_on` first, columns `closed_on`, `task_title`, `kind`, `planned_date`,
`cost` (decimal string or empty), `note`, `recorded_by` (the name, like `recorded_by` of the log:
the board and the accountant see who recorded an entry, owner decision of epic E10). A text cell
a spreadsheet could read as a formula starts with `'`, as in the readings export (section 3).
Anyone else gets `403 FORBIDDEN`; `year` follows the same rule as above (`422 VALIDATION_ERROR`).

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 403 | `FORBIDDEN` |
| 404 | `MAINTENANCE_TASK_NOT_FOUND`, `LOG_ENTRY_NOT_FOUND` |
| 409 | `TASK_ARCHIVED`, `INVALID_TASK_TRANSITION`, `OCCURRENCE_CLOSED` |
| 422 | `VALIDATION_ERROR`, `INVALID_TARGET` |

---

## 12. Uploaded files (`core`), epic E11

*Rules shared by every upload route (docs/epics/E11_FILE_STORAGE.md; storage: docs/SCHEMA.md
section 12). The routes themselves belong to their modules: the photos of an issue are in
section 10.*

### Uploading
- **The body is the file itself**, not a multipart form: `Content-Type` names the file type and
  `Content-Length` is required. Values that are not the file (a title) travel in the query.
- **Photos are JPEG of at most 2560 px on either edge** (`Content-Type: image/jpeg`; `image/jpg`
  and `image/pjpeg`, which some older devices send, are accepted too). Every client
  scales and converts a photo before sending it (docs/FRONTEND_GUIDE.md section 17): the server
  opens no other format and never scales a large photo itself. It still re-encodes every photo:
  the orientation is applied, all metadata (location, camera) is removed and the photo is stored
  as WebP in two sizes, `display` (at most 1920 px) and `thumb` (at most 320 px).
- **`Idempotency-Key`** (optional header, 1-64 characters `A-Z a-z 0-9 _ -`, a new random value
  per file, for example a UUID): an upload repeated with the same key by the same user, after a
  lost answer, returns the stored file with `200` instead of storing it again (also when the
  issue was resolved meanwhile); the first upload answers `201`. The body of a repeated request
  is not read. When the earlier upload is gone meanwhile (a person or the board deleted it, its
  issue ended in a way that deletes photos, a document moved out of the caller's sight), the
  repeat gets `409 UPLOAD_REMOVED`: tell the person it was removed and **do not send it again**.
  A key already used for another file (another owner, or a document of another size) is `409
  IDEMPOTENCY_KEY_REUSED`, a mistake of the client: a new key for every file.
- **Order of the checks:** the route's own rules (404, 403, 409), then the type and the size from
  `Content-Type` and `Content-Length`, then demo mode, the disk, the quota (holding the declared
  size, not the route's cap) and the daily limit; only then the body is read.

### Serving
- `Content-Type` is the stored one (`image/webp` for photos). Every file response carries
  `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox` and
  `Cache-Control: private, max-age=31536000, immutable` (a file never changes; a new one gets a
  new id). Send the access token as for any request and show images from a blob URL; there are
  no public or signed links.
- A deleted file is `404` at once. It is erased 14 days later.

### Limits
- **Quota per association**, set by the operator of the server (`FILES_QUOTA_MB`, default
  2048 MB); photos may not use the last 20% of it, which stays for documents and official votes.
- **At most `FILES_USER_MB_PER_DAY` (20 MB) stored per user and day**, counted as stored (a photo
  is about 0.3 MB): `429 RATE_LIMITED` with `retry_after_seconds` and `reason: DAILY_LIMIT`. The
  chairman and the board (who document issues for everyone) and documents (section 13, uploaded
  by staff) are bounded by the quota only.
- **A busy server** (too many uploads at the same moment, or more than 2 of one account at
  once, counted until a photo is re-encoded): `429 RATE_LIMITED` with `retry_after_seconds` and
  `reason: BUSY`; retry that one file later.
- **A body must arrive within 3 minutes** (also the edge's limit), else `408 UPLOAD_TIMEOUT`.
- **Failed uploads count** (backend task 018): an upload that fails by the client's doing (`400
  UPLOAD_INTERRUPTED`, `408 UPLOAD_TIMEOUT`, `413 FILE_TOO_LARGE` of a body longer than it
  declared, `415
  UNSUPPORTED_MEDIA_TYPE`, `422 INVALID_IMAGE` or `IMAGE_TOO_LARGE`) is recorded, and after 20 in
  24 hours (`FAILED_UPLOADS_PER_DAY`) the account's uploads wait: `429 RATE_LIMITED` with
  `retry_after_seconds` and `reason: FAILED_ATTEMPTS`. `BUSY` never counts.
- **Deleting frees room at once.** Deleted files wait 14 days before they are erased; the deleted
  files of photos, and those of documents, may each use at most their own room once more, beyond
  that uploads of that kind wait (`507 STORAGE_QUOTA_EXCEEDED`, `reason: DELETIONS_PENDING`), so
  deleted photos never block documents. The operator can erase every deleted file at once with
  `python -m src.modules.files erase-deleted` (docs/CONTRACT.md section 5); it refuses while the
  installation is read-only (section 18).
- **Demo mode:** uploads only where the server allows them (dev), with a small quota, and files
  are deleted after about a day; elsewhere `403 UPLOADS_DISABLED`.

### `GET /api/v1/files/usage` (the chairman and the board; task F4)
How much of the association's quota its files use:
```json
{
  "quota_bytes": 2147483648,
  "used_bytes": 412000000,
  "used_percent": 19,
  "pending_deletion_bytes": 12000000,
  "categories": [
    {"category": "photos", "used_bytes": 300000000, "limit_bytes": 1717986918},
    {"category": "documents", "used_bytes": 112000000, "limit_bytes": 2040109466}
  ]
}
```
- `used_bytes` counts the live files, which is what the quota counts: deleting a file frees its
  room at once. `pending_deletion_bytes` are deleted files not erased yet (within 14 days); those
  of each category may add up to at most the `limit_bytes` of that category, beyond that its
  uploads wait for the erasing (`507 STORAGE_QUOTA_EXCEEDED` with `reason: DELETIONS_PENDING`).
  Together they can therefore be more than `quota_bytes`: with the live files the disk holds at
  most about 2.75 times the quota. `used_percent` is rounded down.
- `categories`: the bytes of each class and the most it may fill (photos 80% of the quota,
  documents everything except the reserve for official votes). More categories come with later
  tasks.
- **The room for files** is the quota minus the reserve for official votes (what photos and
  documents together may fill; photos stop earlier, at 80% of the quota). When the files fill 70%
  and 90% of that room, or the photos 70% and 90% of the room for photos, whichever comes first,
  the chairman and the board get `STORAGE_ALMOST_FULL` (section 6), once per threshold and one
  notification per upload (the highest threshold it reached), early enough to act before
  uploads are refused; it can come again only after the usage fell at least 10 points below it.
- Anyone else: `403 FORBIDDEN`.

### Error codes of this section
| Status | `error_code` | When |
| :--- | :--- | :--- |
| 400 | `UPLOAD_INTERRUPTED` | The client went away while sending the body; send the file again |
| 403 | `UPLOADS_DISABLED` | Demo mode without uploads (every deployed environment except dev) |
| 408 | `UPLOAD_TIMEOUT` | The body did not arrive within 3 minutes; send it again |
| 409 | `IDEMPOTENCY_KEY_REUSED` | The `Idempotency-Key` was used for another file |
| 409 | `UPLOAD_REMOVED` | A repeat of an upload that was removed meanwhile; do not send it again |
| 411 | `LENGTH_REQUIRED` | No `Content-Length` |
| 413 | `FILE_TOO_LARGE` | `Content-Length` above the route's cap, or a body longer than it says (`max_bytes` in the body) |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Another `Content-Type`, or the bytes are not that type (for photos: not a JPEG) |
| 422 | `INVALID_IMAGE` | A JPEG that cannot be decoded (cut off, broken), or one built like no camera writes it: more than 64 segments before the first scan or 256 in all, more than 512 KB of metadata, or more than 32 scans |
| 422 | `IMAGE_TOO_LARGE` | Longer than 2560 px on an edge (`max_edge_px` in the body); scale it first |
| 422 | `VALIDATION_ERROR` | A malformed `Idempotency-Key` |
| 429 | `RATE_LIMITED` | The daily limit of the user (`DAILY_LIMIT`), too many failed uploads (`FAILED_ATTEMPTS`), or the server is busy (`BUSY`); `retry_after_seconds`, `Retry-After` |
| 507 | `STORAGE_QUOTA_EXCEEDED` | `reason: QUOTA`: the room of `category` (`photos` or `documents`) is full; `reason: DELETIONS_PENDING`: too many deleted files still wait to be erased |
| 507 | `STORAGE_LOW_DISK` | The server's disk is nearly full |

---

## 13. Documents of the association (`documents`), epic E11 task F3

*Owner decisions of 2026-11-13 (docs/epics/E11_FILE_STORAGE.md section 1a). Upload rules, limits
and errors shared by every upload: section 12.*

### Who sees and who does what
| Audience | Who sees it | Who may upload into it |
| :--- | :--- | :--- |
| `EVERYONE` | every member of the association with shared access (`GET /property/me` `shared_access`: an owner of any object, any member of an apartment), the chairman, the board, the accountant | the chairman, the board |
| `BOARD_AND_ACCOUNTANT` | the chairman, the board, the accountant | the chairman, the board, the accountant |
| `BOARD` | the chairman, the board | the chairman, the board |

- Editing the title, category, audience or date: the chairman and the board.
- Deleting: **only the chairman**. The document disappears at once; its file is erased from the
  server after 14 days.
- Anyone without access to the module (no membership with shared access and no staff role; a tenant of a parking space or a garage only): `403 FORBIDDEN`.
  A document the caller may not see, of another building or deleted: `404 DOCUMENT_NOT_FOUND`.
- Documents are kept until the chairman deletes them (in demo mode about a day at most: a
  document whose file expired disappears from the list).
- A repeat with the same `Idempotency-Key` of a document that was deleted, whose file expired, or
  that moved into an audience the caller no longer sees: `409 IDEMPOTENCY_KEY_REUSED`.

### Document object (`DocumentView`)
```json
{
  "id": "uuid",
  "title": "General meeting minutes 2026",
  "category": "GENERAL_MEETING_MINUTES",
  "audience": "EVERYONE",
  "document_date": "2026-05-20",
  "size_bytes": 482133,
  "created_at": "2026-11-13T10:00:00Z",
  "updated_at": "2026-11-13T10:00:00Z",
  "mine": false,
  "can_edit": false,
  "can_delete": false,
  "uploaded_by": null
}
```
- `category`: `ARTICLES` (the articles of association), `GENERAL_MEETING_MINUTES`,
  `BOARD_MINUTES`, `CONTRACT`, `INVOICE` (an invoice or a certificate of work done),
  `FINANCIAL_REPORT`, `INSURANCE`, `HOUSE_RULES`, `OTHER` (more may come; show an unknown one as
  "Other").
- `document_date`: the date of the document itself, or `null`. `mine`: the caller uploaded it.
- `uploaded_by`: for the chairman, the board and the accountant the privacy badge of section 0
  without an apartment context, never a raw name; `null` for residents.

### `POST /api/v1/documents?title=...&category=...&audience=...&document_date=YYYY-MM-DD`
The PDF is the body (`Content-Type: application/pdf`, `Content-Length`, at most 20,000,000
bytes), optionally `Idempotency-Key` (section 12). `title` 1..200 characters, `category`,
`audience` required, `document_date` optional; the title is one line (no tabs or line breaks).
Answers the `DocumentView` with `201`, or `200`
for a repeat with the same key.
- The accountant may upload only with `audience=BOARD_AND_ACCOUNTANT`; residents never upload:
  `403 FORBIDDEN`.
- `document_date`: from 1900-01-01 to five years from today; an empty value means no date.
- The title is one line of visible text (no tabs or line breaks, not only invisible
  characters). The download's file name is made from it; a title that already ends in `.pdf`
  keeps one extension.
- The file must start with `%PDF-`: otherwise `415 UNSUPPORTED_MEDIA_TYPE`. It is stored as
  sent and never opened by the server.

### `GET /api/v1/documents/upload-options`
What the upload form may offer the caller:
`{"can_upload": true, "audiences": ["BOARD_AND_ACCOUNTANT"], "categories": [...], "max_bytes": 20000000}`.
`can_upload` is false for residents and wherever uploads are switched off (a demo without
uploads); `audiences` are those the caller may upload into.

### `GET /api/v1/documents?category=CONTRACT&limit=50&offset=0`
The documents the caller sees, newest first (`created_at`). `limit` 1..100.

### `GET /api/v1/documents/{document_id}`
One `DocumentView`.

### `GET /api/v1/documents/{document_id}/file`
The PDF, `Content-Type: application/pdf`, always as an attachment (`Content-Disposition:
attachment` with a file name made from the title), streamed from disk, with the headers of
section 12 except the cache: `Cache-Control: private, no-store` (a document's name and audience
can change). A document whose file is missing on the server: `404 DOCUMENT_NOT_FOUND`.

### `PATCH /api/v1/documents/{document_id}` (the chairman and the board)
`{"title"?, "category"?, "audience"?, "document_date"?}` (`document_date: null` clears it).
Returns the `DocumentView`.

### `DELETE /api/v1/documents/{document_id}` (the chairman)
`204`.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 400 | `UPLOAD_INTERRUPTED` |
| 403 | `FORBIDDEN`, `UPLOADS_DISABLED` |
| 404 | `DOCUMENT_NOT_FOUND` |
| 408 | `UPLOAD_TIMEOUT` |
| 409 | `IDEMPOTENCY_KEY_REUSED`, `UPLOAD_REMOVED` |
| 411, 413, 415 | `LENGTH_REQUIRED`, `FILE_TOO_LARGE`, `UNSUPPORTED_MEDIA_TYPE` |
| 422 | `VALIDATION_ERROR` |
| 429 | `RATE_LIMITED` |
| 507 | `STORAGE_QUOTA_EXCEEDED`, `STORAGE_LOW_DISK` |

## 14. Building chat (`chat`)

One short-lived chat per building, for residents to coordinate when something happens (a leak,
smoke, a power cut). Owner decisions of 2026-11-14/15 (issue
[#142](https://github.com/Chemoday/apartment-association-platform/issues/142)):
- **Who takes part:** the chat is the room of the apartments (epic E14): every active member of an
  apartment of the building (tenants included), and the chairman and the board by their role.
  Anyone else (an owner or a tenant of a parking space or a garage without an apartment, an
  accountant without an apartment) does not: `403 FORBIDDEN` on the message endpoints;
  `GET /api/v1/chat` still answers, with `can_take_part: false`. A message is signed by the
  author's first apartment; an `author_apartment_id` that is not one of the author's apartments
  is `422 INVALID_AUTHOR_APARTMENT`.
- **Messages live 2 hours** and are then deleted for good. They are never edited or deleted by
  hand; nobody moderates them.
- **The chairman's switch is the only control:** the building setting `chat.enabled` (section 9),
  `false` by default. Turning it off makes every message unreadable at once and deletes them
  within a minute; after turning it on again the chat starts empty.
- **No notifications** of any kind and no domain events. The text of a message never goes into
  logs, traces, notifications or backups.
- **No push channel to the client:** the client asks for new messages while the chat is open
  (docs/FRONTEND_GUIDE.md section 20). A successful poll writes no request log line.

### Message object (`ChatMessageView`)
```json
{
  "id": 1043,
  "body": "Water in the basement, entrance 2. Who has the key?",
  "author_badge": {"display_label": "Apt. 14", "role_badge": "OWNER"},
  "created_at": "2026-11-15T09:12:03Z",
  "expires_at": "2026-11-15T11:12:03Z",
  "is_own": false
}
```
- `id`: an integer cursor; it only grows within a building, in the order the messages were
  accepted. Not a counter of messages.
- `author_badge`: the author's privacy badge for `author_apartment_id` (section 1, "Author badge
  rules"); a chairman or board member writing without an apartment is shown as `Chairman` /
  `Board`.
- `expires_at`: `created_at` + 2 hours; the client drops the message from the screen then.
- `is_own`: the caller wrote it.

### `GET /api/v1/chat`
The state of the chat and its recent activity, for the indicator on the home screen. Any user of
the building.
```json
{
  "enabled": true,
  "turned_on_at": "2026-11-15T08:00:00Z",
  "can_take_part": true,
  "recent_count": 6,
  "recent_minutes": 10,
  "last_message_at": "2026-11-15T09:12:03Z",
  "history_hours": 2,
  "max_length": 500
}
```
- `recent_count`: messages of the last `recent_minutes` (10) minutes; `last_message_at`: the
  newest message, `null` when there is none.
- `turned_on_at`: when the chairman last turned the chat on (`null` while it is off). Saving
  the setting again with the same value does not change it.
- When the chat is off, or the caller does not take part, `recent_count` is `0` and
  `last_message_at` is `null`.

### `GET /api/v1/chat/messages?after=1043&limit=100`
Messages of the chat, oldest first. Participants only; `409 CHAT_DISABLED` while the chat is off.
- Without `after`: the newest `limit` messages of the last 2 hours. With `after`: the messages
  whose `id` is greater, up to `limit`. `limit`: 1..200, default 100.
- Response: `{"messages": [ChatMessageView, ...], "cursor": 1043, "has_more": false,
  "turned_on_at": "2026-11-15T08:00:00Z"}`. `cursor`
  is the `id` of the last returned message, or `after` (or `null`) when there is none; pass it
  as `after` next time. `has_more`: more messages follow the last one returned (ask again at
  once).
- A message older than 2 hours, or written before the chat was last turned on, is never
  returned. `turned_on_at` as in `GET /api/v1/chat`: when it differs from the value of the
  previous answer, the chat was off meanwhile and the client clears the messages it shows (a
  client that polled past an off/on cycle never saw a `409`).
- `after` larger than the largest possible id (2^63 - 1): `422 VALIDATION_ERROR`.

### `POST /api/v1/chat/messages`
```json
{"body": "Water in the basement, entrance 2. Who has the key?", "author_apartment_id": null}
```
Returns `201` with the `ChatMessageView`. Participants only; `409 CHAT_DISABLED` while the chat
is off (both checked before the body and the apartment).
- `body`: 1..500 characters after trimming, free text rules of section 4.
- `author_apartment_id`: one of the caller's apartments (else `422 INVALID_AUTHOR_APARTMENT`);
  omitted or `null`: the caller's first apartment, or none for a chairman or board member without
  one.
- At most **30 messages a minute and 600 an hour** per person: `429 RATE_LIMITED` with
  `retry_after_seconds`, `reason` (`MINUTE_LIMIT` / `HOUR_LIMIT`) and a `Retry-After` header;
  when both limits are reached, the one with the longer wait.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 403 | `FORBIDDEN` |
| 409 | `CHAT_DISABLED` |
| 422 | `VALIDATION_ERROR`, `INVALID_AUTHOR_APARTMENT` |
| 429 | `RATE_LIMITED` |

## 15. Translation of user content (`translation`), epic E15

A resident translates a text of the building into the language of their interface with one
click (docs/epics/E15_AI_TRANSLATION.md). The server reads the text itself: no endpoint accepts a
text to translate. Every endpoint needs a signed-in user of the building.
- **Available** only when the server has an AI provider for the translation (docs/DEPLOYMENT.md,
  "AI providers") and the chairman turned on the building setting `translation.enabled`
  (section 9, `false` by default).
- **What can be translated** (`entity_type`): `POST` (any post type: `title`, `body`),
  `COMMENT` (`body`), `ISSUE` (`title`, `description`), `POLL` (`title`, `description`, the
  `text` of each question, the `value` of each option). The caller must be able to read it
  exactly as through its own `GET`; a hidden comment has no text to translate.
- **Never the caller's own content:** `403 OWN_CONTENT`.
- **Shared cache:** a translation is stored per entity, target language and version of the text,
  and served to every reader of the entity; a cached answer costs no quota. An edit makes a new
  version.
- The translation is made by a language model; links, e-mail addresses, phone numbers, IBANs
  and personal codes are kept as they are and never sent to the provider. The answer is plain text.

### `GET /api/v1/translations`
```json
{"available": true, "max_chars": 12000}
```
- `available`: the server offers the translation and the building has it on. The client shows
  the "Translate" button only then.
- `max_chars`: the largest text (all fields together) that can be translated at once.

### `POST /api/v1/translations`
```json
{"entity_type": "POST", "entity_id": "uuid", "target_locale": "ru"}
```
- `target_locale`: `en`, `et` or `ru`; the client sends the language of its interface.
- Response `200` (`TranslationView`):
```json
{
  "entity_type": "POST",
  "entity_id": "uuid",
  "target_locale": "ru",
  "source_locale": "et",
  "same_language": false,
  "content_version": "9f2c...e1",
  "fields": {
    "title": "...",
    "body": "...",
    "description": null,
    "questions": null
  }
}
```
- `source_locale`: the language the model found, `en`, `et`, `ru` or `other`.
- `same_language: true`: the text is already in `target_locale`; `fields` then hold the original
  text. When the server sees it without asking the provider (a Russian text for `ru`), no quota
  is used; when the model says so, the call counted like any other.
- `content_version`: the SHA-256 (hex) of the source fields; it changes when the text is edited.
  The client keeps a translation per entity and version.
- `fields`: the fields of the entity type, the others `null`. For a poll, `questions` is
  `[{"question_id": "uuid", "text": "...", "options": [{"option_id": "uuid", "value": "..."}]}]`
  in the order of the poll. An empty field of the source (a poll without a description) is
  `""` and is not sent to the provider.
- **Quotas** (server settings, docs/DEPLOYMENT.md): new translations per user per hour,
  characters per user per UTC day, and characters per installation per UTC month when the operator
  sets that limit (none by default). A translation is
  counted before the provider is asked, so a failed one counts too; a cached one never does.
  Exceeded: `429 RATE_LIMITED` with `capability: "TRANSLATION"`, `reason` (`USER_HOURLY`,
  `USER_DAILY`, `INSTALLATION_MONTHLY`), `retry_after_seconds` and a `Retry-After` header.
- `403 TRANSLATION_DISABLED`: the server has no provider for it, or the building has it off.
- `404 SOURCE_NOT_FOUND`: no such entity, or the caller may not read it.
- `422 NOTHING_TO_TRANSLATE`: fewer than 4 characters, no letter, or a hidden comment.
  `422 TEXT_TOO_LONG`: the fields together are longer than `max_chars`.
- `503 AI_UNAVAILABLE`: the provider did not answer in time, refused, or its answer failed the
  checks (a field missing or empty, a number, link or contact changed, a link or contact added,
  a length far from the source). Nothing is cached then; the client may offer to try again later.

### Error codes of this section
| Status | `error_code` |
| :--- | :--- |
| 403 | `OWN_CONTENT`, `TRANSLATION_DISABLED` |
| 404 | `SOURCE_NOT_FOUND` |
| 422 | `VALIDATION_ERROR`, `NOTHING_TO_TRANSLATE`, `TEXT_TOO_LONG` |
| 429 | `RATE_LIMITED` |
| 503 | `AI_UNAVAILABLE` |

## 16. Health of an installation (`src/core`), epic E17

For operators and uptime monitors, not for the client app. Outside `/api/v1` and without a
session. Design: docs/epics/E17_OPERATIONS_READINESS.md, H3 and H4.

### `GET /health` and `GET /health/ready`
- `/health`: the process answers. `200 {"status": "ok"}`.
- `/health/ready`: the database answers `SELECT 1`. `200 {"status": "ok", "database": "ok"}`,
  or `503 DATABASE_UNAVAILABLE`. Docker's health check and `deploy.sh --wait` use it; no key.

### `GET /health/detail`
- **Header:** `Authorization: Bearer <HEALTH_TOKEN>`. Without the setting `HEALTH_TOKEN`, without
  the header or with a wrong key: `404 NOT_FOUND` (the error format of section 0), the same answer
  in all three cases, so a caller without the key learns nothing about the installation.
- **Status:** `200` when `status` is `ok`, `503` when it is `failing`; the body is the same.
- **Cost:** computed at most once per 30 seconds; `checked_at` says when. Never runs a probe.

```json
{
  "status": "ok",
  "checked_at": "2026-12-05T09:00:00Z",
  "database": {"status": "ok", "latency_ms": 2},
  "migrations": {"status": "ok", "database": "043", "image": "043"},
  "marker": {"status": "ok"},
  "loops": [
    {"name": "domain-event-relay", "status": "ok", "interval_seconds": 5,
     "last_success_age_seconds": 3}
  ],
  "probes": [
    {"name": "database_write", "status": "ok", "interval_seconds": 60, "age_seconds": 41,
     "duration_ms": 4, "error_code": null}
  ],
  "outbox": {"status": "ok", "pending": 0, "oldest_age_seconds": 0},
  "operating": {"read_only": false, "read_only_since": null, "maintenance": null}
}
```

| Part | `status` | Counts as failing |
| :--- | :--- | :--- |
| `database` | `ok`, `failing` | `failing`: the database part (four short queries) failed or did not finish within 5 s; the answer then comes at once, so a monitor timeout of 10 s is enough |
| `migrations` | `ok` (same revision), `ahead` (the database is newer: a rollback, docs/DEPLOYMENT.md "Rollback"), `behind` (the image is newer: the migration did not run), `unknown` | `behind`, `unknown` |
| `marker` | `ok`, `mismatch` (`core_instance` names another installation), `missing`, `unknown` (the database did not answer) | everything but `ok` |
| each loop | `ok`, `stale` (no successful pass for three intervals and at least 5 minutes) | `stale` |
| each probe | `ok`, `failing`, `pending` (not run yet; for good when the setting `HEALTH_PROBES_ENABLED` is `false`) | `failing` |
| `outbox` | `ok`, `late` (the oldest unpublished event is older than 10 minutes), `unknown` (the database did not answer; `pending` and `oldest_age_seconds` absent) | `late`, `unknown` |
| `operating` | no `status`: read-only and the maintenance notice as the process applies them (section 18), `read_only_since` and the notice's times in UTC; read on every call, never 30 seconds late | never |

- `loops` lists the loops that run (a loop switched off by its setting is absent), with
  `last_success_age_seconds` `null` before the first successful pass; `probes` lists the probes
  of this installation (`database_write`, `files_write`, and `email` when the plugin
  `common.email_smtp` is on).
- A failing probe carries a machine code in `error_code`: `TIMEOUT`, `DATABASE_READ_ONLY`,
  `DATABASE_ERROR`, `FILES_NOT_WRITABLE`, `SMTP_AUTH_FAILED`, `SMTP_UNAVAILABLE`,
  `SMTP_NOT_SUPPORTED`. Never an exception text, an address or a host name.
- Technical fields only: no names, e-mail addresses, counts of people or texts.

## 17. Statistics of an installation (`src/app/stats`), task stats/1
An operator command, not an endpoint: `uv run python -m src.app.stats [--json]` (in a container:
`docker exec aap-<env>-backend-1 python -m src.app.stats --json`). For the operator of the
installation: its costs, how far it is within a hosting package, and whether its features are
used. Nothing faces a network. Computed on each run from a few counting queries and a walk of the
files directory; reading it a few times an hour costs nothing worth noting.

- **Output and exit codes** (docs/CONTRACT.md section 5): 0 with the numbers; 12 without a
  database connection; 5 on an unexpected error. Without `--json` the same numbers as text for a
  person. With `--json` the `result` of the `operator-command/1` line is the object below, whose
  own `schema` is `stats/1`.
- **Counts, never people.** Every value is a number or a period: no name, e-mail address,
  apartment number, text or id. Counts that concern people (accounts, actions) are given exactly,
  with no threshold (owner decision of 2026-12-07); they tell whether the site is used, not who
  uses it. Nothing is recorded per person for them: they are counted from what the installation
  already keeps.

```json
{
  "schema": "stats/1",
  "computed_at": "2026-12-07T10:15:00Z",
  "database": {"bytes": 48234496},
  "files": {"bytes": 10485760, "count": 412},
  "accounts": {
    "users": 38, "chairmen": 1, "board": 2, "accountants": 1, "active_last_7_days": 21,
    "apartments": 24, "apartments_with_members": 17, "open_invitations": 3
  },
  "limits": {"translation_characters_per_month": 300000},
  "last_24_hours": {"outbox_published": 57, "outbox_failed": 0},
  "months": [
    {
      "month": "2026-12",
      "email": {"sent": 120, "failed": 3},
      "translation": {"characters": 84210, "calls": 310},
      "usage": {
        "readings_submitted": 61, "issues_reported": 4, "comments": 12,
        "official_notices": 2, "emergency_alerts": 0, "forum_topics": 3, "board_topics": 1,
        "apartment_threads": 2, "chat_messages": 40, "polls_opened": 1, "ballots_cast": 15,
        "documents_added": 1, "files_added": 9, "maintenance_log_entries": 3
      }
    },
    {"month": "2026-11", "email": {"sent": 0, "failed": 0}, "...": "the same fields"}
  ]
}
```

| Field | Meaning |
| :--- | :--- |
| `computed_at` | When the numbers were computed (UTC) |
| `database.bytes` | The size of the installation's database (`pg_database_size`) |
| `files.bytes` | Every byte under `FILES_DIR` on disk: originals, their variants (previews) and unfinished uploads |
| `files.count` | Stored files not deleted (one file with all its variants counts once) |
| `accounts.users` | Active accounts, of any role |
| `accounts.chairmen`, `board`, `accountants` | Active accounts with that building role (the rest are residents) |
| `accounts.active_last_7_days` | Accounts with a sign-in session used in the last 7 days. Counted from the sessions kept for security, which are deleted a week after they end, so 7 days is the longest window they answer for |
| `accounts.apartments` | Objects of kind `APARTMENT` (not parking spaces or garages) |
| `accounts.apartments_with_members` | Apartments with at least one current member who has an active account |
| `accounts.open_invitations` | Invitations not accepted and not expired |
| `limits.translation_characters_per_month` | The setting `AI_TRANSLATION_CHARS_PER_MONTH`; `null` without a limit |
| `last_24_hours.outbox_published`, `outbox_failed` | Domain events published, and given up after their last attempt, in the last 24 hours |
| `months` | The current UTC month, then the previous one, so that the last hours of a month are not lost between two reads |
| `month` | The UTC month, `YYYY-MM`; every count of the object is for the whole month, from its first instant to its last |
| `email.sent`, `email.failed` | E-mails the mail server accepted, and attempts that failed (a refusal, an unreachable server, a timeout). Every e-mail counts: notifications, sign-in links, invitations and test e-mails. A retried e-mail counts one failure per failed attempt |
| `translation.characters`, `calls` | Characters charged to the AI translation, and calls to the provider (module `ai`) |
| `usage.readings_submitted` | Meter readings entered by residents (not by the board: a chairman's or accountant's own apartment counts as the board's), corrections included |
| `usage.issues_reported` | Issues reported |
| `usage.comments` | Comments on posts of any kind |
| `usage.official_notices`, `emergency_alerts`, `forum_topics`, `board_topics`, `apartment_threads` | Posts of that kind |
| `usage.chat_messages` | Messages of the building chat. The chat keeps a message 2 hours, so this one is a counter kept per month, not a count of rows |
| `usage.polls_opened` | Polls opened |
| `usage.ballots_cast` | Ballots cast (a changed ballot counts once) |
| `usage.documents_added` | Documents of the association added |
| `usage.files_added` | Files uploaded (photos and documents) |
| `usage.maintenance_log_entries` | Entries of the maintenance log |

- A count of rows counts what was added in the month and is still a row of the database. A post,
  document or file deleted later stays a row (marked deleted) and still counts as added; only a
  row the installation has removed for good, such as a purged file, no longer counts. The
  counters (`email`, `chat_messages`, `translation`) count every event.
- A field is never removed within `stats/1`; new fields may be added (docs/CONTRACT.md,
  "Stability").

## 18. Read-only mode and the maintenance notice (`src/core/operating`), backend task 003

An operator (a hosting's tooling, or a person on the server) switches them with the commands of
docs/CONTRACT.md section 8: read-only before a restore, a move to another server or a long
migration, so the site stays readable while nothing changes; the notice ahead of planned work.
Both survive a restart of the backend; neither survives a restore from a backup.

### `GET /api/v1/operating-mode` (no sign-in)

```json
{"read_only": false, "maintenance": {"starts_at": "2027-01-05T00:00:00Z", "ends_at": "2027-01-05T03:00:00Z"}}
```

- `maintenance` is `null` without a notice and once its `ends_at` has passed. It is shown from
  the moment the operator sets it (usually a few days ahead) until `ends_at`, to everyone: the
  sign-in page included. Times are UTC; the client shows them in the person's time zone.
- **The texts are the app's own**, in each of its languages: the operator sends only the times,
  never a text. A notice of planned work (with its start and end), and while `read_only` a notice
  that changes are not possible for now.
- The answer is what this process applies; a change reaches it within 2 seconds. The client asks
  when it starts, on each sign-in and every few minutes, and at once after a `503 READ_ONLY`.

### What read-only does

- Every request that is not `GET`, `HEAD` or `OPTIONS` is answered `503 READ_ONLY` (section 0)
  before any route reads it, on every path. Reads work as usual.
- **Except signing in and out:** `POST /api/v1/auth/magic-link`, `.../magic-link/redeem`,
  `.../password/login`, `.../refresh`, `.../logout`, and `DELETE /api/v1/auth/sessions` and
  `.../sessions/{session_id}` keep working, or every session would end within 15 minutes; and
  `POST /api/v1/translations` (section 15), which translates what people read. What they write
  lives as long as this database: after a move or a restore from a backup taken in read-only
  mode, people sign in again.
- **Refused like every write**, though nobody in the app asked for a change: the one-click
  unsubscribe of section 6 (the person tries again later; no notification e-mail goes out
  meanwhile) and the Telegram webhook (Telegram sends the update again later, for a limited time).
- **Background work that creates data, sends messages or deletes what cannot come back
  pauses:** the notification dispatcher and scheduler (no e-mail, Telegram or push goes out;
  sign-in links do, since signing in works), the invitation queue, the maintenance publisher, the
  reading period opener, the register watch, the hourly auth clean-up (expired sign-in links and
  sessions, undecided join requests past their 30 days, and the erasure of accounts whose closing
  was due: an erasure cannot be undone) and the files janitor (deleted files and unused uploads
  are not removed from the disk while a backup or a move may be copying them). They catch up
  within an hour after read-only ends: every deletion due meanwhile, personal data included,
  happens that much later, so read-only is meant to stay short (the length of a backup or a
  move).
  **What continues:** the relay of domain events (its notifications wait for the dispatcher), the
  health probes, the purge of chat messages after 2 hours (that promise keeps its time; the chat
  is never in a backup) and the clean-ups of the AI and translation caches. A paused loop still
  reports to `/health/detail` (never stale).
- **The client** keeps showing what it has, hides or disables the actions that write while
  `read_only` is true, and explains a `503 READ_ONLY` with its notice instead of an error.


## 19. The management pulse (`src/app/pulse.py`), backend task 010

The counts of the dashboard's management strip for the chairman and the board, in one request:
what waits for them, with no list and no personal data. Each count leads to its own screen
(sections 7, 11 and 12), which stays the place to act. A composition of the modules' public
services (docs/ARCHITECTURE.md section 21).

### `GET /api/v1/management/pulse` (the chairman and the board)

`Cache-Control: no-store`. Response `200 ManagementPulse`:

```json
{
  "join_requests": {"waiting": 3},
  "end_requests": {"pending": 2, "actionable": 1},
  "maintenance": {"overdue": 1, "due": 2},
  "connections": {"connected": 34, "objects": 60},
  "storage": {"used_percent": 19, "level": "OK"}
}
```

| Block | Who gets it (`null` for the others) | Counts |
| :--- | :--- | :--- |
| `join_requests` | the chairman, signed in (outside demo mode: no join requests there) | `waiting`: the undecided join requests of the building, as `GET /auth/join-requests` lists them |
| `end_requests` | the chairman and the board, signed in | `pending`: the `PENDING` requests to end owner access; `actionable`: those the caller can confirm or reject now (`can_confirm` or `can_reject` of `GET /auth/end-requests`), over the newest 200 of them |
| `maintenance` | the chairman and the board | `overdue`, `due`: the tasks whose current occurrence is `OVERDUE` or `DUE` (the `state` of `TaskView`; the `state` filter of `GET /maintenance/tasks`) |
| `connections` | the chairman, signed in | `connected` and `objects`: `summary.connected` and `summary.apartments` of `GET /auth/connections` (objects of every kind) |
| `storage` | the chairman and the board | `used_percent` as in `GET /files/usage`; `level`: `OK`, `HIGH` (the files fill 70% of their room, or the photos 70% of theirs), `CRITICAL` (90%): the thresholds of the `STORAGE_ALMOST_FULL` notification |

- **Who:** the chairman and the board (`200`); anyone else, the accountant included,
  `403 FORBIDDEN`. A block the caller may not read is `null`, never a `403`: the client shows the
  blocks it gets and keeps no role table of its own.
- **Signed in:** the three blocks of section 7 (`join_requests`, `end_requests`, `connections`)
  need a session (`Authorization: Bearer`); with the demo header (section 0) they are `null`,
  like the account endpoints themselves. `maintenance` and `storage` come either way.
- **Cost:** about the cost of opening the connection overview once (it looks at every object of
  the building) plus a few counting queries; ask it when the dashboard opens and after the person
  acts on one of the items, never on a timer.

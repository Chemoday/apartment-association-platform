# System Architecture: Pragmatic Modular Monolith

## 1. Architectural Pattern
The system is designed as a **Modular Monolith** in Python 3.12+ (FastAPI + SQLAlchemy 2.0 Async + PostgreSQL). It balances strict domain isolation with zero boilerplate.

```text
src/
├── core/                      # Infrastructure: config, database, event bus and outbox, telemetry,
│                              # migrations, errors, the installation marker, images, security
├── modules/                   # The domain; property is the base every module may use
│   ├── property/              # Building, apartments and other objects, users, memberships
│   ├── auth/                  # Sign-in, sessions, invitations, join codes
│   ├── meters/                # Meters, periods, readings, audit log
│   ├── communication/         # Emergency alerts, notices, forum, board-apartment threads
│   ├── notifications/         # Deliveries, preferences, channel bindings, routes per event
│   ├── governance/            # Polls
│   ├── issues/                # The building issue tracker
│   ├── maintenance/           # The maintenance calendar and log
│   ├── documents/             # The association's documents
│   ├── chat/                  # The building chat
│   ├── files/                 # Shared file storage (core_files), used by documents and issues
│   ├── ai/                    # The AI layer: AiGate, quotas and usage by capability (E15)
│   ├── translation/           # Translation of user content on a click (E15)
│   └── building_settings/     # Settings per building (core_building_settings)
├── app/                       # Assembly: demo data, the demo switcher, filling the building,
│                              # the models registry, the OpenAPI export; imported by main.py,
│                              # CLIs and tests only
├── plugins/                   # Plugin names are dotted paths: "common.csv_export"
│   ├── registry.py            # Protocol definitions & dynamic plugin loader
│   ├── common/                # Generic: csv_export, email_smtp, telegram, webpush, fcm_push,
│   │                          # ai_google (E15)
│   └── countries/             # Country-specific adapters (ISO 3166-1 alpha-2)
│       └── ee/                # Estonia: the building register
└── main.py                    # create_app: routers, the event bus, background loops
```

**Three layers, one direction** (issue #205). `src/core` is infrastructure and imports no module,
with one exception: `core/security.py` asks `property` for the current user and `auth` whether
the session is active, because every router needs it (`core/events_registry.py` only loads the
modules' event classes by name, the way plugins are loaded). `src/modules` is the domain: a module
uses another only through its `service.py`, `schemas.py` and `events.py` (section 2), and
`property` is the base the others build on. `src/app` assembles the modules and may use any of
them; nothing in `core`, `modules` or `plugins` imports it. The demo data (`app/seed.py`,
`app/seed_completion.py`) is the one place that writes the tables of other modules directly,
because the demo needs fixed ids and dates that no service offers (issue #206); the models
registry imports every model for Alembic, and the OpenAPI export (`python -m src.app.openapi`)
builds the whole app. Tests over the imports keep the direction (`tests/core/test_layers.py`).

## 2. Strict Module Isolation Rules

**Vertical slice structure per module:**
- `models.py` — Private SQLAlchemy models. NEVER imported outside the module.
- `schemas.py` — Public Pydantic DTOs for API and inter-module contracts.
- `policies.py` — Pure Python domain validation functions (zero DB dependencies, fast unit testing).
- `service.py` — The public services for routers and other modules.
- `events.py` — Domain events published on the event bus.
- `router.py` — Thin FastAPI HTTP endpoints.

**Other modules use a module only through `service`, `schemas` and `events`**, never through its other files (`tests/core/test_layers.py`).

**A big service becomes several services by responsibility** (review item Q-11). When a module's service grows past about 1000 lines, or serves clearly separate groups of callers, `service.py` becomes a package `service/`: one file per service, named after what it is responsible for; `service/__init__.py` re-exports the public services and names (its `__all__` is the module's public surface, so the import path `src.modules.<m>.service` does not change); shared internals live in private files of the package: a class that two or more services hold (a store with the session, the clock the tests set and shared queries) in `store.py`, plain constants and helpers in `common.py`. The FastAPI dependencies of the services (`get_*_service`) sit in `service/__init__.py` (property, meters); module `auth` keeps those of all its services in its router, its invitations included. Services are plain classes over the request's session, and a service that needs another builds it from the same session (composition, as module `auth` does). There is no facade class, no mixins, and no abstract base class for a single implementation; abstractions are `typing.Protocol` at real extension points only (plugins, channels, the event bus). Module `property` is split this way:

| Service | Responsible for | Main callers |
| :--- | :--- | :--- |
| `ProfileService` | the current user (`get_current_user`), `/me`, the privacy mode and the language | `core/security.py`, the property router |
| `AudienceService` | who a target, a poll or a notification reaches, and how to reach them (recipients, electors, people with roles, delivery contacts, `targeting_clause`, `target_problem_in_building`) | notifications, governance, communication, maintenance, auth |
| `AuthorBadgeService` | the privacy badge masker: masked author badges, and the named badges of the board's exceptions | communication, chat, documents, issues, meters, maintenance |
| `BuildingService` | buildings and objects: the building card, apartments, apartment cards, references, locks, the paper mark, reading deadlines, creating the first building and its apartments | meters, issues, auth, the filling of the building |
| `MembershipService` | changes to people for `auth` (4.2): creating users, opening and ending memberships, roles, closing accounts, the people lock | auth |
| `PeopleService` | reads about people for `auth` (4.2): active users by id or e-mail, memberships, owners and tenants, people of the building, connection rows | auth, communication |
| `ServiceContactService` | the service contacts: the public list without sign-in and the chairman's changes (docs/API.md section 1) | the property router |

Module `auth` splits its invitations the same way (`auth/invitations/`, 4.1). Module `meters` has seven services; five of them share a `ReadingStore` (`meters/service/store.py`: periods and their locks, targets, histories, the audit row, the reading event and the clock):

| Service | Responsible for | Main callers |
| :--- | :--- | :--- |
| `MeterDeviceService` | the meters of a building: whether it has any, creating them | the filling of the building |
| `ReadingPeriodService` | the monthly periods: opening, listing, status changes, and the reads for the reading reminders | the period opener, the notifications scheduler, the router |
| `ReadingSubmissionService` | submitting a reading (the resident's and the board's), its checks and locks | the router |
| `ReadingEstimateService` | the board's estimates of the missing readings during the review | the router |
| `ReadingDashboardService` | the resident's meters screen | the router |
| `ReadingMatrixService` | the chairman matrix of a period and its export | the router |
| `ReadingHistoryService` | an apartment's readings and consumption, the building's consumption, the audit trail | the router |

Every path that locks a period and its meters takes the period first, then the meters (`ReadingStore.period`), so a submission, an estimate and a status change never deadlock.

**A long service method becomes an orchestrator of named steps** (Q-12). A method over about 100 lines is split into private steps in the same file; pure decisions go to `policies.py` with unit tests; the order of locks and checks stays visible in the orchestrator. A branch per member of an enum (texts, checks) is a table keyed by the enum, with a test that every member is covered.

**Database foreign keys vs. ORM relationships:** PostgreSQL enforces foreign keys across tables (e.g., `meters.apartment_id -> property_apartments.id`). SQLAlchemy `relationship()` across module boundaries is FORBIDDEN. Cross-module data is fetched via public Service methods returning DTOs.

**In-memory async event bus:** Side effects (e.g., sending notifications on emergency alerts, logging anomalies) are decoupled via domain events. Services add them to the request's `EventOutbox`; they are published on the event bus only after the request's transaction commits (see docs/BACKEND_CONVENTIONS.md, section 2.B). Events are also stored in `core_domain_events` in the same transaction (`src/core/domain_events.py`; docs/SCHEMA.md section 6), and a relay publishes any event that a crash or a failing handler left unpublished. Delivery is at least once and unordered, so every subscriber is idempotent and order-independent (details: docs/BACKEND_CONVENTIONS.md 2.B). The table doubles as the event history of the building.

**Glossary: an apartment is an object of ownership of any kind** (epic E14). `property_apartments.kind` is `APARTMENT`, `PARKING` or `GARAGE`; the code, the tables and the API keep the name "apartment" (`apartment_id`, `ApartmentDTO`), and the screens and the texts say "apartment", "parking space" or "garage" by kind. "Unit" is not used for it: a unit is the voting unit of a poll and the unit of a meter. A number names an object only together with its kind (`ObjectRef`, `parse_object_ref`, `BuildingService.apartment_by_ref`); the order of objects is `object_sort_key` (its SQL form, `APARTMENT_ORDER` in `property/service/common.py`, is kept equal by a test); the badge label is `object_label` (`Apt. 14`, `P14`, `G12`). Every text that names an object has a variant per kind in the catalogue (`<key>.PARKING`, `<key>.GARAGE`, falling back to the apartment text), because Russian and Estonian put the object in a case and agree the verb with it, so a name of the kind cannot be inserted into one sentence. The default object of a request: `first_object_in` for the badge of posts, comments and chat messages; `chosen_object` for issue reports and ballots (the only object; with several, the only apartment).

**The shared spaces** (epic E14, section 3.5): a membership gives shared access (`ApartmentMembershipDTO.shared_access`) unless it is `TENANT` of a `PARKING` or `GARAGE`; `CurrentUserDTO.shared_access` is true when any active membership gives it. The documents and the issue tracker use it in place of "any active membership", each keeping its own clause for the staff (the role decides first). The chat follows its room's target instead: the building's room is `BUILDING_ROOM` = `ALL_BUILDING` (a constant of the chat module), so a person takes part through a membership inside that target, the board by its role, and a message is signed by the first object inside it.

**Who a post, a poll or a notice reaches: one rule** (epic E14, section 3.1). Every target is a `TargetDTO(scope, entrance, apartment_ids, kinds)` (`property/schemas.py`; scopes `ALL_BUILDING` = the apartments, `ALL_OBJECTS` = every object, `KINDS`, `ENTRANCE`, `APARTMENT_LIST`; the rule is per object, so a person is reached through each of their objects that the target holds), checked by `AudienceService.target_problem_in_building(building_id, target)` (the consistency of its fields, then whether its entrance or its apartments exist, with the messages of `INVALID_TARGET`). Who is reached is the pure rule `apartment_in_target(target, *, apartment_id, kind, entrance)`, used by the recipients and the electors; the SQL of visibility is `AudienceService.targeting_clause(user, *, scope, entrance, apartment_ids, kinds, member_only)` over the caller's own columns (`Post.target_*`, `Poll.target_*`), so property never imports another module's models. `member_only`: a poll is seen only through a membership; without it the staff (accountant, chairman, board) also see posts to `ALL_BUILDING`, `ALL_OBJECTS` and to `KINDS` that include apartments, by their role. Tests keep the SQL equal to the rule (`tests/communication/test_targeting.py`, the poll test of `tests/governance/test_api.py`). The pure pieces other modules share live in `property/schemas.py`; `property/policies.py` is used inside property only. Among them `target_check_sql(prefix, nullable)`, the text of the CHECK constraint that keeps a target's columns consistent (`comm_posts`, `gov_polls`, the notice of `maint_tasks`), built from `ObjectKind` (issue #201).

**Role sets** (issue #200). The groups of building roles are defined once in `property/schemas.py`, next to `BuildingRole`: `BOARD_ROLES` (chairman and board), `STAFF_ROLES` (chairman, board and accountant) and `BILLING_ROLES` (chairman and accountant). A module that has a rule of its own names it after the rule (`PUBLISHER_ROLES = BOARD_ROLES` in communication), so the rule can change later without touching the other modules; a module that only means "the board" imports the shared set.

**Plugins** receive plain DTOs defined in `src/plugins/registry.py`, never ORM models, and have **no database access**. Which plugins run is configuration (`ENABLED_PLUGINS`), so a self-hosted instance enables its country adapters without code changes.

## 3. Module `notifications` (epic E1)

Design and the reasoning behind it: [docs/epics/E1_NOTIFICATIONS.md](epics/E1_NOTIFICATIONS.md). Tables: docs/SCHEMA.md section 5. API: docs/API.md section 6.

**Status:** the module, the subscriber, the in-app channel, the feed and preferences exist since task N2 (`src/modules/notifications/`); the dispatcher and the e-mail channel since N3; Telegram linking, the webhook and `common.telegram` since N4; WebPush subscriptions and `common.webpush` since N5. `NotificationChannel`, `OutgoingMessage` and `DeliveryResult` (3.2) are in `src/plugins/registry.py` since N7's stub together with `register_channel` / `channel` / `channels`, and `InboundChannel` / `InboundLink` since N4 (`InboundLink.command` is `start` or, since N8, `stop`); the scheduler (3.3) since N6; the FCM plugin (3.2) is planned for N7. Clients poll for in-app notifications; there is no WebSocket (docs/epics/E1_NOTIFICATIONS.md 6.5).

### 3.1 Place in the system
- It **only consumes**: it subscribes to domain events and calls other modules' system-level service methods (3.4). It also handles `UserAccountClosed` from `auth` (4.1) by deleting the person's bindings, preferences, link codes and deliveries. No other module imports it, so `NOTIFICATIONS_ENABLED=false` removes it (no subscriber, no loops, no routes) and everything else works unchanged.
- **Per-app event bus.** The bus lives on `app.state.event_bus` (created in `create_app`); `get_event_bus(request)` reads it from there, and the domain event relay uses the same bus. Notifications subscribes in `create_app` on that app's bus, so a test app never inherits handlers of another app. The module registers one database-using handler per event type: in tests all handlers share one session and the bus runs handlers concurrently.
- The subscriber reads its session factory from `app.state.notifications_session_factory` on every event (default: the app's `async_session_factory`); `tests/conftest.py::db_app` points it at the test session. The dispatcher and the scheduler will get theirs the same way.

### 3.2 Channel plugins
New protocols in `src/plugins/registry.py`, next to `ReadingExporter`:

```python
class NotificationChannel(Protocol):
    name: str  # "email", "telegram", "webpush", "mobile_push"

    async def send(self, message: OutgoingMessage) -> DeliveryResult: ...


class InboundChannel(Protocol):  # optional; implemented by common.telegram
    def verify(self, headers: Mapping[str, str]) -> bool: ...  # False -> 404

    def parse_inbound(self, body: bytes) -> InboundLink | None: ...  # None -> ignored, 200

    async def reply(self, chat_id: int, text: str) -> DeliveryResult: ...  # the bot's answer
```

- `InboundLink(chat_id, chat_type, code)`: a `/start <code>` message (`code` is `""` for a bare `/start`); any other update is `None`.
- Registry additions: `register_channel(channel)`, `channel(name) -> NotificationChannel | None`,
  `channels()`; a plugin that also implements `InboundChannel` is found through `channel(name)`.

- `OutgoingMessage` (address, locale, event type, subject, body, deep link, plus `urgent` for emergencies, a `collapse_key` and `expires_at`, used by push channels, and since N8 an `unsubscribe_url` that the e-mail channel turns into the `List-Unsubscribe` headers) is built at send time and never stored or logged; its `repr` hides the address, subject, body and link, and it is never passed to `asdict`/`vars` or into log fields. `DeliveryResult` carries `ok`, `retryable`, `error_code` and `revoke_binding`; no provider text.
- The notifications service owns every table: bindings, link codes, deliveries. Plugins only verify, format and send.
- Plugins read their own settings through `registry.settings` (the app's `Settings`, passed to `build_plugin_registry`); a plugin whose settings are incomplete raises in `register()`, so the app does not start.
- **Message texts** are rendered by the notifications module, never by a plugin: an emergency is the post's title and body as written; every other text is a system text from `src/modules/notifications/messages.csv` (`key,en,ru,et`), picked by the delivery's `locale`, with English when a cell is empty. Placeholders are `{name}` from a fixed set per key and are substituted once (a title containing `{body}` stays literal). The CSV is the only file in the repository that may contain non-English text. Adding a language is one CSV column plus a `Locale` value and a migration of the two `locale` checks.
- Plugins: `common.email_smtp`, `common.telegram`, `common.webpush`, *(N7)* `common.fcm_push` (native phone app through Firebase Cloud Messaging; today a stub that refuses to load). `in_app` is built in.
- **Startup checks.** With any external channel enabled, the app refuses to start without
  `PUBLIC_BASE_URL`; with `common.telegram`, `common.webpush`, `common.fcm_push` or (since N8, for
  the unsubscribe tokens) `common.email_smtp` also without `NOTIFICATIONS_HASH_SECRET` (at least
  32 bytes). Each plugin also needs its
  own settings: SMTP host and sender; bot token, bot username and a webhook secret of at least
  32 characters in `[A-Za-z0-9_-]`; the VAPID keys and subject; the FCM project id and a readable
  service account file.
- **Demo mode (owner decision).** While `DEMO_MODE_ENABLED=true` (anyone can act as anyone),
  external channels are treated as unavailable: no linking, and the dispatcher never calls an
  external plugin. Only `in_app` works. There is no override. Every environment today (docker
  compose, dev, prod) runs in demo mode and keeps the external plugins disabled, so the startup
  checks never fire there. E-mail, Telegram and WebPush are verified by automated tests that run
  with `DEMO_MODE_ENABLED=false` and a test JWT (`JWT_SECRET_KEY` set in the test). Using them for
  real needs a real login first (docs/BACKLOG.md B-7).

### 3.3 Background loops
Both start in the app lifespan, stop on shutdown, and have switches (`NOTIFICATIONS_DISPATCHER_ENABLED`, `NOTIFICATIONS_SCHEDULER_ENABLED`); tests turn them off and call one tick directly.
- **Dispatcher** (every 5 s), lease protocol:
  1. A short transaction claims up to 10 rows: `(status = 'PENDING' AND next_attempt_at <= now()) OR (status = 'SENDING' AND lease_until < now())`, both with `attempts < 5`, `ORDER BY priority, next_attempt_at FOR UPDATE SKIP LOCKED`. It sets `SENDING`, `lease_until = now() + 5 min`, `attempts = attempts + 1`. In the same transaction, expired `SENDING` rows with `attempts = 5` become `FAILED` (`LEASE_EXPIRED`, `lease_until = NULL`), also selected with `SKIP LOCKED`.
  2. Send-time checks (`SKIPPED` with an `error_code`): the alert was resolved, the person is no longer in the alert's target (`SUBJECT_NOT_FOUND`, the visibility rule of the post, epic E14), the binding is revoked, the user is inactive, the e-mail is gone, a non-mandatory preference was switched off, demo mode, an `EMERGENCY_PUBLISHED` delivery whose row is more than 1 hour old (`EMERGENCY_TOO_OLD`, any external channel: the retry backoff must not bring an alert late). Then the sends run with no transaction open, at most 5 at a time (one slow provider must not hold a whole batch, and the emergency the next batch claims first, for ten timeouts in a row), each cut off after 10 s as a whole (`CHANNEL_TIMEOUT`, retryable; the SMTP client may spend up to 10 s more saying goodbye, so about 20 s at worst; WebPush: no redirects), so a batch of 10 fits in the 5-minute lease. A row whose checks or rendering fail (`PREPARE_ERROR`, retryable) never stops the rest of the batch.
  3. One short transaction per row records `SENT`, `FAILED`, `SKIPPED`, the next retry or a deferral (a reading reminder outside 09:00–21:00 local time: `PENDING` until the next 09:00, the attempt not counted), **fenced**: `UPDATE … WHERE id = :id AND status = 'SENDING' AND attempts = :claimed_attempts`. Zero updated rows means another worker took over after the lease expired, and the result is dropped. Every move out of `SENDING` sets `lease_until = NULL`. A retryable failure on the fifth attempt becomes `FAILED`, never `PENDING`.
  An expired lease is claimed again, so delivery is at least once. Retry backoff: 1 min, 5 min, 30 min, 2 h (5 attempts in total).
- **Scheduler** (`src/modules/notifications/scheduler.py`, every 10 min). A tick has two short transactions, reminders and then clean-up, each under `pg_try_advisory_xact_lock` (a process that does not get the lock skips); a failing stage never blocks the other, and each period runs in its own savepoint, so one broken period never blocks the rest:
  - **reading reminders:** for every open period whose deadline is near (`policies.reminder_due`: from `READING_REMINDER_DAYS_BEFORE` days before the local deadline day, 09:00–21:00 local time, never after `due_date`) that has no `reading_deadline:{period_id}` rows yet, it inserts `READING_DEADLINE` notifications for `reading_submitters(apartments_missing_readings(period))`, through the subscriber's `notify` (preferences, external targets). The rows are the "done" marker, so a period is reminded once, also after a restart; a period without a row (nothing missing, nobody to ask, or every recipient switched reminders off) is checked again on the next tick. The rows are inserted in the tick's transaction rather than through a domain event: the scheduler is part of this module, and the rows and the marker must be one unit. The dispatcher skips a reminder whose `due_date` has passed (`DEADLINE_PASSED`), and one that would go out outside 09:00–21:00 local time (a retry, an outage) goes back to `PENDING` until the next 09:00 without spending an attempt (or is skipped when that is after `due_date`);
  - **clean-up:** deliveries older than `NOTIFICATIONS_RETENTION_DAYS` (also the "published" rows of an emergency still active after that long, so its "resolved" then reaches nobody; accepted, alerts are resolved within days); then bindings revoked before that which no delivery refers to; link codes and link attempts older than 24 hours. Plain `DELETE`s: enough at the scale of a building; batch them and index `binding_id` if volumes grow.

### 3.4 Contracts with other modules
System-level methods (no request caller; `can_read_post` and `may_answer` take a `CurrentUserDTO` loaded by `get_current_user`), returning DTOs, used only by notifications:

| Module | Method | Returns |
| :--- | :--- | :--- |
| `property` | `AudienceService.resolve_recipients(building_id, target)` | `list[RecipientDTO(user_id, locale)]`: active users with a membership in a targeted apartment |
| `property` | `AudienceService.users_with_roles(building_id, roles)` | `list[RecipientDTO]` |
| `property` | `AudienceService.has_delivery_email(user_id)` | `bool`, for the channel list of the preferences (the address never leaves) |
| `property` | `AudienceService.reading_submitters(apartment_ids)` | `list[RecipientDTO]`: active members with `can_submit_readings` |
| `property` | `AudienceService.with_delivery_email(user_ids)` | `set[UUID]`: who of them has an e-mail address, for the subscriber (one query per event) |
| `property` | `AudienceService.get_delivery_contact(user_id)` | `DeliveryContactDTO(email)` or `None` (inactive users get `None`) |
| `property` | `AudienceService.is_user_active(user_id)` | `bool` (send-time check) |
| `property` | `AudienceService.get_recipient(user_id)` | `RecipientDTO` of an active user or `None`: who redeems a Telegram link code, and the language of the bot's reply |
| `meters` | `ReadingPeriodService.open_periods_due_within(until, *, now)` (status `OPEN_FOR_RESIDENTS`, `now < due_date <= until`) | `list[DuePeriodRefDTO(period_id, building_id, period_code, due_date)]` |
| `meters` | `ReadingPeriodService.apartments_missing_readings(period_id)` | `list[UUID]`: apartments with an active meter and no reading |
| `communication` | `get_emergency_ref(post_id, lock_for_share=False)` | `EmergencyRefDTO` regardless of status, or `None`. The subscriber reads it with a share lock and notifies nobody about an alert that is already resolved: events are unordered, and the lock makes a concurrent resolve wait until the "published" rows are stored |
| `communication` | `get_thread_ref(post_id)` | `ThreadRefDTO(post_id, building_id, apartment_id)` of an `APARTMENT_THREAD`, or `None` (E8/P3) |
| `communication` | `can_read_post(user, post_id)` | `bool`: whether this user (a `CurrentUserDTO` from `ProfileService.get_current_user`) sees the post under the one visibility rule of docs/API.md section 4; used for thread recipients and again right before sending |
| `property` | `ProfileService.get_current_user(user_id)` | `CurrentUserDTO` of an active user with their active memberships, or `None` (the same loader as for requests) |
| `property` | `BuildingService.apartment_ref(apartment_id)` | `ApartmentRefDTO(apartment_id, building_id, number)`: the apartment number for `APARTMENT_MESSAGE*` params |
| `property` | `AudienceService.get_recipients(user_ids)` | `list[RecipientDTO]` of the active users among them (`POLL_OPENED`) |
| `governance` | `get_poll_audience(poll_id)` | `PollAudienceDTO(poll_id, building_id, is_open, closes_at, user_ids)` or `None`: who may answer the poll now (the eligible members of its snapshot apartments, or its snapshot people) |
| `governance` | `get_poll_ref(poll_id)` | `PollRefDTO(poll_id, building_id, is_open, closes_at)` or `None`: the poll's state right before a `POLL_OPENED` message is sent (`POLL_NOT_OPEN`, the current deadline in the text) |
| `issues` | `get_issue_ref(issue_id)` | `IssueRefDTO(issue_id, building_id, status, is_open, urgent, category, entrance)` or `None`: the issue's state for the texts and the send-time checks (`ISSUE_ENDED`, `URGENT_CLEARED`, `STATUS_OUTDATED`) |
| `issues` | `follower_ids(issue_id)` | `list[UUID]`: who follows the issue (`ISSUE_STATUS_CHANGED`); never returned by the API |
| `maintenance` | `get_occurrence_ref(occurrence_id)` | `OccurrenceRefDTO(occurrence_id, task_id, building_id, title, due_date, is_open, task_active)` or `None`: the task's title and state right before a `MAINTENANCE_DUE` message is sent (`TASK_DONE`, `TASK_NOT_ACTIVE`) |
| `issues` | `can_see(user, issue_id)` | `bool`: whether this user (a `CurrentUserDTO`) sees the issue under the rules of `GET /issues/{id}`; checked right before sending (`SUBJECT_NOT_FOUND`) |
| `governance` | `may_answer(user, poll_id)` | `bool`: whether this user (a `CurrentUserDTO`) may answer the open poll now, under the rules of `PUT .../ballot`; checked right before sending (`SUBJECT_NOT_FOUND`) |

- `EmergencyRefDTO`: `post_id`, `building_id`, `author_user_id`, `is_active`, `target_scope`, `target_entrance`, `target_apartment_ids`, `title`, `body`, `category`. The body is read only by the dispatcher, right before an emergency message is rendered, and never logged.
- **Locale** is resolved when a delivery row is inserted (`RecipientDTO.locale`, else `DEFAULT_LOCALE`) and stored on the row, so the dispatcher needs no extra lookup.
- **Shared targeting rule.** Whether an apartment matches `ALL_BUILDING` / `ENTRANCE` / `APARTMENT_LIST` is one pure predicate. Property uses it for recipients; communication's visibility stays a SQL filter, and tests assert that both select the same apartments.
- **Staff without an apartment** are not recipients through targeting, even for `ALL_BUILDING` (visibility differs on purpose: an accountant without an apartment can read `ALL_BUILDING` posts in the feed). They are notified only through role rules: the chairman and board for emergencies, the chairman and accountants for `PERIOD_REVIEW`.
- **Documented exception to the e-mail rule.** Elsewhere no DTO carries a raw e-mail. `DeliveryContactDTO` exists only for delivery: the dispatcher asks for one user's address right before sending, keeps it in memory for that send, and never logs or stores it. The `property/schemas.py` docstring states this exception (E1/N2).

### 3.5 Settings
| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `NOTIFICATIONS_ENABLED` | `true` | The whole module |
| `NOTIFICATIONS_DISPATCHER_ENABLED` / `NOTIFICATIONS_SCHEDULER_ENABLED` | `true` | The loops |
| `NOTIFICATIONS_RETENTION_DAYS` | `180` | Deletion of old deliveries and of bindings revoked before that |
| `READING_REMINDER_DAYS_BEFORE` | `2` | Reminder lead time; sent between 09:00 and 21:00 local time |
| `INSTANCE_TIMEZONE` | `Europe/Tallinn` | Local time for `due_date` and texts |
| `DEFAULT_LOCALE` | `et` | Language when `core_users.locale` is `NULL` |
| `PUBLIC_BASE_URL` | empty | Base of deep links in external messages; required when an external channel is enabled |
| `NOTIFICATIONS_HASH_SECRET` | empty | Key of the HMAC for chat ids, endpoints, FCM tokens, link codes and unsubscribe tokens (N8); required with `common.telegram`, `common.webpush`, `common.fcm_push` or `common.email_smtp`. Never rotate it without rehashing: active addresses would lose their uniqueness and open link codes would stop working |
| `SMTP_HOST`, `SMTP_PORT` (`587`), `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS` (`starttls` or `tls`; `none` only outside production) | | `common.email_smtp`: an SMTP client to an external provider, one account or sender per environment; no mail server in the image (docs/epics/E1_NOTIFICATIONS.md 6.1) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, `TELEGRAM_WEBHOOK_SECRET` | | `common.telegram` (one bot per environment) |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | | `common.webpush`: the key pair as base64url (65 and 32 bytes; `python -m src.plugins.common.webpush generate-vapid-keys`, one pair per environment) and a `mailto:` or `https:` contact for the push services. The app refuses to start when the public key does not belong to the private key |
| `FCM_PROJECT_ID`, `FCM_SERVICE_ACCOUNT_FILE` | | `common.fcm_push` *(N7)*: the Firebase project and the path of a mounted service account key file (never the key itself in the environment) |

### 3.6 Where an event's rules live (routes, checks, specs)
Every notification event has three parts, each in one place (issues #197, #198):
- **Its spec** — `EVENT_SPECS` in `notifications/policies.py`: one `EventSpec(on, mandatory, daytime)` per
  `NotificationEventType`. `on` is the set of channels switched on by default (a channel not listed is off),
  `mandatory` cannot be switched off (`EMERGENCY_PUBLISHED`, `ISSUE_URGENT`), and `daytime` waits for 09:00
  at night on external channels. `DEFAULT_PREFERENCES` (the matrix of docs/API.md section 6),
  `MANDATORY_EVENTS` and `DAYTIME_EVENTS` are derived from it.
- **Its route** — who gets it, at event time: a handler registered with `@route(DomainEventClass)` in
  `notifications/routes/<source module>.py` (`communication`, `governance`, `issues`, `maintenance`, `meters`,
  `property`, `files`, `auth`). It reads the source module's refs through its service (3.4) and returns a list
  of `Fanout(event_type, recipients, dedup_key, subject, params)`; one domain event may give several
  notification types (`ApartmentMessagePosted` gives `APARTMENT_MESSAGE` and `APARTMENT_MESSAGE_TO_BOARD`),
  and an empty list notifies nobody. The subscriber subscribes one generic `handle(event)` for every route:
  a session, the route, `notify` for each fan-out, a commit.
- **Its send-time check** — whether it still matters right before the dispatcher sends it: a function
  registered with `@check(*notification types)` in the same file. It gets a `SendContext` (the session, the
  claimed row, and the person as a `CurrentUserDTO`, loaded once) and returns a skip
  code (`SUBJECT_NOT_FOUND`, `POLL_NOT_OPEN`, `TASK_MOVED`, ...) or `Fresh(params, title, body)` for the
  rendering (the poll's current deadline, a renamed task's title, an emergency's own text). It is looked up
  by the notification type alone.

Three handlers stay outside the routes because they are not a fan-out: `EmergencyAlertPublished` (the share
lock on the alert and the one-hour window for external channels), `EmergencyAlertResolved` (one "resolved"
per "published" that was sent, on the same channel and device) and `UserAccountClosed` (deletes the person's
rows). Reading reminders come from the scheduler (3.3), not from an event, and are checked by the
dispatcher's own deadline rule.

Guard tests keep the three parts complete: every `NotificationEventType` has a spec and either a check or a
place in the explicit `NO_CHECK` set, and every domain event the module handles has a route or one of the
three handlers, and every type has its text function in `messages.TEXTS`.

**Adding a notification event:** the domain event in the source module; the `NotificationEventType` value;
its `EVENT_SPECS` line; a route and a check in `routes/<source module>.py`; a dedup key in `policies.py`; the
texts in `messages.csv` and their function in `messages.TEXTS`; docs/API.md section 6. **Adding a channel:** its plugin (3.2), the `Channel` value,
`CHANNEL_PLUGINS`, the address in `Dispatcher._address`, and the specs that switch it on by default.

### 3.7 Privacy and observability
No names, e-mails, phones, chat ids, push endpoints and their keys, FCM tokens, link codes, bot tokens or message bodies in logs or spans (httpx request logs are silenced because Bot API URLs carry the token, and the scrubber masks token patterns). Spans carry `event_type`, `channel`, `status`, `delivery_id`; the send span `notifications.deliver` joins the trace of the request that caused the event (`notif_deliveries.trace_id`). Metrics: `notifications.deliveries` (counter by `channel` and `status`: sent, failed, skipped, retry), `notifications.revoked_bindings`, `notifications.reminded_periods` and `notifications.deleted_rows` (by `table`).

## 4. Module `auth` (epic E7)

Design: [docs/epics/E7_LOGIN.md](epics/E7_LOGIN.md). Tables: docs/SCHEMA.md section 7. API: docs/API.md section 7. Contract of task A1; implemented by A2-A5. **Status:** all of them are live:
- `src/modules/auth/` with sessions and refresh tokens, and the session check in `get_current_user`;
- signing in with an e-mail link, with the silent limits and the demo-mode rule (`links.py`), and the auth e-mails (`mail.py`, `messages.csv`, with the catalog loader in `src/core/messages.py`);
- the startup checks of 4.7, and the hourly clean-up of sessions, links, attempts and invitations;
- the invitation queue (`queue.py`, epic E13 task R4a): a worker in the app process sends queued invitation e-mails with pacing and retries (4.9);
- invitations, registration and accepting (the package `invitations/`: `InvitationService` for the chairman's and the owners' invitations and the records the accounts read, `BulkInvitationService` for the lists and the join requests of E13 R4a, `InvitationAcceptanceService` for the invitee's link, registration and accepting, `InvitationQueueService` for the queue's worker, over the shared `InvitationStore`), residents, roles, ending memberships and closing accounts (`accounts.py`, the event in `events.py`), and the first-chairman command (`__main__.py`);
- the optional password (`passwords.py`, A5): Argon2id hashes in `core_user_identities` (its model now in `src/modules/auth/models.py`), the login with its throttling, and set, change and remove.

### 4.1 Place in the system
- **Tables:** `src/modules/auth/` owns `core_user_identities` (moved from `property`), `auth_sessions`, `auth_refresh_tokens`, `auth_invitations`, `auth_tokens`, `auth_attempts`, and since E13 R4c `auth_join_codes`, `auth_join_requests` and `auth_join_decisions`. `property` keeps users, apartments and memberships.
- **Dependencies point one way:**
  - `auth` reads and changes users and memberships only through the system methods of the property services in 4.2 (`MembershipService`, `PeopleService`, `BuildingService`, `AudienceService`), never through `property` models;
  - `auth` sends e-mail through the plugin registry (4.5);
  - `property` never imports `auth`;
  - `src/core/security.py` asks `auth` whether a session is active (4.4), the same way it already asks `property` for the current user.
- **Events:** `auth/events.py` defines `UserAccountClosed(user_id, building_id)`, ids only, stored durably in the transaction that closes the account. `src.modules.auth.events` is added to `_MODULE_EVENT_MODULES` in `src/core/events_registry.py`. Notifications subscribes to it and deletes the person's bindings, preferences, link codes and deliveries.
  - **A backstop, because the event reaches nobody while `NOTIFICATIONS_ENABLED=false`:** the notifications clean-up (3.3) asks `AudienceService.inactive_user_ids` about the users it still has rows for, and deletes those rows of closed users. Turning notifications on later leaves nothing behind.
- **Routers:** `/api/v1/auth/...`, including the chairman's user administration (roles, memberships, closing).

### 4.2 Contracts with `property` (system-level, no `CurrentUserDTO`)
| Method | Returns / does |
| :--- | :--- |
| `PeopleService.find_active_user_by_email(email)` | `UserRefDTO(user_id, building_id, building_role, locale)` or `None`; canonical match |
| `PeopleService.user_ref(user_id)` | `UserRefDTO` of an active user, or `None` (closed or unknown) |
| `MembershipService.create_user(building_id, email, full_name, phone, locale, building_role)` | the new user id (registration) |
| `MembershipService.open_membership(user_id, apartment_id, relation_type, privacy_display_mode)` | Creates the membership, or reopens an ended one (`ended_at = NULL`, `started_at = now()`, the given relation and mode, `can_vote` only for `OWNER`). Returns the membership id, or `None` without any change when an active membership already exists |
| `MembershipService.raise_to_owner(membership_id)` | Turns an active `TENANT` or `RESIDENT` membership into `OWNER` (`can_vote = true`, the privacy mode stays), under the same locks as `set_building_role`; returns whether it changed anything (an `OWNER` invitation accepted by a tenant of that apartment) |
| `PeopleService.membership_ref(membership_id)` / `PeopleService.active_membership(user_id, apartment_id)` | `MembershipRefDTO(membership_id, user_id, apartment_id, building_id, relation_type)` of an active membership, or `None` |
| `MembershipService.end_membership(membership_id)` | Sets `ended_at`; returns whether the user still has an active membership or a staff role. Under the same locks as `set_building_role` (as is `open_membership`), so the automatic closing cannot be skipped by two ends at once, nor close an account that gains a membership meanwhile |
| `MembershipService.set_building_role(user_id, role)` | Refuses to leave a building without an active chairman (`LastChairmanError`). Like every method below that changes people, it first takes the building's people lock (a transaction advisory lock), then the user's row, always in this order: two concurrent step-downs cannot both pass and never deadlock |
| `MembershipService.close_account(user_id)` | Ends all memberships; `is_active = false`; e-mail and phone `NULL`, name `"Former resident"`; module `auth` deletes the `core_user_identities` rows (its own model since A5) in the same transaction. Refuses the last active chairman, under the same locks |
| `PeopleService.active_users_by_emails(emails)` | `dict[str, UUID]`: which of these canonical e-mails (held by `auth` in invitations) belong to active users; no address leaves `property` (closing deletes the invitations to the person's e-mail) |
| `BuildingService.building_ids()` | every building of the installation (the first-chairman command) |
| `BuildingService.apartment_by_ref(building_id, kind, number)` / `BuildingService.apartment_ref(apartment_id)` | `ApartmentRefDTO(apartment_id, building_id, number)` or `None` |
| `MembershipService.lock_people(building_id)` | The building's people lock (a transaction advisory lock, re-entrant). Module `auth` takes it before it locks invitation rows (create, resend, delete, accept), so every path locks in one order: this lock, an apartment, an invitation, then its tokens and other single rows |
| `BuildingService.lock_apartment(apartment_id)` | `SELECT … FOR UPDATE` on the apartment row, held for the transaction, so the tenant limit cannot be exceeded by concurrent invitations |
| `PeopleService.is_owner_of(user_id, apartment_id)` | active `OWNER` membership of an active user |
| `PeopleService.active_tenant_count(apartment_id)` | active `TENANT` memberships of active users |
| `PeopleService.apartment_residents(apartment_id)` | `list[ResidentDTO(user_id, membership_id, relation_type, display_label, since)]`, badge rules of API section 0 |
| `PeopleService.building_people(building_id)` | `list[PersonDTO(user_id, building_role, display_label, memberships: list[PersonMembershipDTO(membership_id, apartment_id, apartment_number, relation_type, display_label, since)])]` of all active users of the building (staff without a membership included), each with only their active memberships; badge rules of API section 0; already in the order of API section 7 (for `GET /auth/users`) |
| `PeopleService.membership_end_times(membership_ids)` | `dict[UUID, datetime \| None]`: when each membership ended (for the retention of invitations) |
| `PeopleService.building_roles(user_ids)` | `dict[UUID, str \| None]`: the current `building_role` of each user, `None` for a closed or unknown one (for the retention of `STAFF` invitations) |
| `AudienceService.inactive_user_ids(user_ids)` | which of these users are closed (for the notifications backstop, 4.1) |
| `PeopleService.has_active_owner(apartment_id)` | whether a `TENANT` invitation still applies |
| `PeopleService.active_chairman_count(building_id)` | active users with `CHAIRMAN` (`is_active` filtered; a closed account keeps its old `building_role`) |
| `PeopleService.connection_rows(building_id, apartment_id=None)` | `list[ConnectionRowDTO(apartment_id, number, entrance, on_paper, owners, tenants)]` of every apartment (or of one) in the order of the apartment list, with the active `OWNER` and `TENANT` memberships of active users counted, in one query (the connection overview of epic E13 R4b) |
| `BuildingService.set_on_paper(building_id, apartment_id, on_paper)` | Sets the chairman's paper mark; returns `False` when the apartment is not in that building |
| `BuildingService.building_name(building_id)` | The association's name, or `None` (the join page and the sheets of E13 R4c) |

### 4.3 Which rows are "active"
Every query that resolves people filters closed accounts (`core_users.is_active`) and ended memberships (`property_memberships.ended_at IS NULL`). Since A4 all of them do, with a test per row (`tests/property/test_active_rows.py`):

| Query (property services) | `is_active` | `ended_at IS NULL` |
| :--- | :--- | :--- |
| `get_current_user` (the source of every permission check) | yes | yes (A4) |
| `get_me`, `update_locale` | through `get_current_user` | yes (A4, via `get_current_user`) |
| `update_privacy_mode` (own membership) | through `get_current_user` | yes (A4): an ended membership is `404 MEMBERSHIP_NOT_FOUND` |
| `resolve_recipients` (emergency targeting) | yes | yes (A4) |
| `users_with_roles` | yes | n/a (no memberships) |
| `building_people` (new in A4) | yes | yes |
| `reading_submitters` | yes | yes (A4) |
| `has_delivery_email`, `with_delivery_email` | yes (A4) | n/a |
| `get_delivery_contact`, `get_recipient`, `is_user_active` | yes | n/a |
| `get_masked_author_badges` | no (history: closed authors keep a masked badge) | yes (A4): an ended membership counts as "no longer a member" |
| `has_active_members` (E8/P2: a thread needs a reader) | yes | yes |
| `list_apartments`, `get_building` | n/a | n/a |
| `connection_rows` (E13 R4b, the connection overview) | yes: a membership of a closed account is not counted | yes; tested in `tests/auth/test_connections.py` |
| demo user list (`src/app/demo.py`) | yes; apartment and relation come from the static `DEMO_USERS`, not from live memberships | n/a |

### 4.4 Sessions in `get_current_user`
- **A Bearer token with `sid`** is accepted only while that session is active and belongs to `sub` (one indexed lookup).
- **`auth_time`** is the input of the "recent sign-in" check (10 minutes) for the password endpoints. A token without `auth_time` never counts as recent.
- **A token without `sid`,** minted by `create_access_token` in tests, is accepted only with `AUTH_ALLOW_SESSIONLESS_TOKENS=true`. That is false by default; the test settings set it. The app never issues one.
- **The demo header** works as today for the rest of the API, and is refused by all of API section 7.

### 4.5 E-mails of `auth`
- **Sender:** the e-mail plugin (`registry.channel("email")`, `common.email_smtp`) directly, not through notifications. Login must not depend on `NOTIFICATIONS_ENABLED`, and a token must never be stored in a delivery row.
- **When:** in detached work (`src/modules/auth/background.py`, an `asyncio` task the app keeps and drains on shutdown), after its own commit. Not FastAPI `BackgroundTasks`: Starlette runs those inside the response call, so the request's duration in logs, spans and metrics would show whether an account exists.
  - The plain token lives only in memory until then.
  - A failed send is logged with the error code only; the person asks again, or the inviter resends.
  - **Bounds:** at most 3 run at once and 500 wait; past that new work is dropped, except the
    security notices of a password set or removed (only a signed-in person causes them). Before
    `POST /auth/magic-link` spawns anything, an in-memory filter counts the requests of the
    address (IPv4, or the /64 of IPv6) and spawns nothing past 20 an hour, the limit the
    database counts too, so one address cannot fill the queue for everyone.
- **Texts:** en, ru and et in `src/modules/auth/messages.csv`, with the catalog format of E1.
  - The catalog loader moves from `src/modules/notifications/messages.py` to `src/core/messages.py`.
  - The repository language guard (`tests/core/test_repository_language.py`) is extended to allow Cyrillic in both CSV files.
- These e-mails are transactional and carry no unsubscribe link (E1/N8).
- Without the e-mail plugin nothing is sent, so the sign-in link cannot work; the operator command warns about it (API section 7).

### 4.6 Demo mode
- Every endpoint of API section 7 works in demo mode (owner decision: demo mode stays on everywhere for now). They refuse the demo header, so account pages need a real sign-in.
- **E-mails in demo mode** go out only with `AUTH_MAIL_IN_DEMO=true`; otherwise the endpoints answer as usual and send nothing.
  - The app refuses to start with `AUTH_MAIL_IN_DEMO=true` unless `ENVIRONMENT` is `local`, `dev` or `test`, an allowlist, so an unknown name fails closed.
  - Dev may set it only once it is behind a password gate (Caddy `basic_auth`, docs/DEPLOYMENT.md), a precondition of A3. Locally, Mailpit catches everything.
  - Optionally, `AUTH_DEMO_MAIL_DOMAINS` (comma-separated) restricts the recipients in demo mode.
- **Leaving demo mode later** (an owner decision; docs/epics/E7_LOGIN.md 3.8):
  1. rotate `JWT_SECRET_KEY` and `AUTH_HASH_SECRET`;
  2. delete all password identities;
  3. review the accounts and invitations created during demo mode;
  4. configure a real SMTP sender.

### 4.7 Settings
| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `JWT_SECRET_KEY` | empty | Now required, at least 32 bytes |
| `AUTH_HASH_SECRET` (`SecretStr`) | empty | Key of every `auth` hash; required, at least 32 bytes. Rotating it ends every session and voids every open link and invitation |
| `JWT_ACCESS_TOKEN_TTL_MINUTES` | `15` (was `60`) | Lifetime of access tokens |
| `AUTH_SESSION_IDLE_DAYS` / `AUTH_SESSION_MAX_DAYS` | `7` / `90` | Refresh cookie lifetime (extended on use), and the hard cap of a session |
| `MAX_TENANTS_PER_APARTMENT` | `3` | Active tenants plus pending tenant invitations per apartment |
| `AUTH_MAIL_IN_DEMO` | `false` | Send login e-mails while demo mode is on (4.6) |
| `AUTH_DEMO_MAIL_DOMAINS` | empty | Optional recipient domains allowed in demo mode |
| `AUTH_ALLOW_SESSIONLESS_TOKENS` | `false` | Accept tokens without `sid` (tests only, 4.4); refused at startup unless `ENVIRONMENT` is `local`, `dev` or `test` |
| `AUTH_CLEANUP_ENABLED` | `true` | The hourly clean-up loop (docs/SCHEMA.md 7, retention) |
| `AUTH_INVITATION_MAILS_PER_HOUR` | `30` | At most this many invitation e-mails per installation in any hour (4.9); a regular mailbox limits how much it sends |
| `AUTH_JOIN_CODE_DAYS` | `30` | How long a join code on paper is valid (E13 R4c, docs/API.md 7) |
| `AUTH_INVITATION_QUEUE_ENABLED` | `true` | The invitation queue worker (4.9); tests drive its tick by hand |

- **Where the secrets are checked:** in `create_app` / the app startup, not by a field validator. `Settings()` is built at import time, and `python -m src.app.openapi`, migrations, the seed and the CLI must keep working without a `.env`.
- **Values:** `docker-compose.yml` and the test settings get local-only values; each deployed environment gets its own in `.env` (docs/DEPLOYMENT.md). `tests/core/test_security.py` changes accordingly (A2).

### 4.8 Privacy, security and observability
- **Never in logs, spans or metrics:** e-mails, tokens, passwords, cookies, IP addresses, the raw `User-Agent`. Only keyed hashes are stored.
- **New scrubber markers:** `refresh`, `magic`, `client_ip`, `ip_address`, `user_agent`, and `join_code` (E13 R4c: the code of a sheet; the join request's `full_name`, `phone` and `email` are covered already). It already has `token`, `email`, `password`, `secret`, `cookie` and `authorization`.
- **Spans** carry `auth.method`, `auth.outcome` (`signed_in`, `failed`, `throttled`, and for invitation links `registration_required` or `sign_in_to_accept`) and the session id.
- **Metrics:** `auth.sign_ins` (by method and outcome) and `auth.revoked_sessions` (by reason).
- **Hashing:** Argon2id (`argon2-cffi` defaults of RFC 9106: 3 passes, 64 MiB, 4 lanes) runs in a thread pool, at most 2 at a time, so a burst of logins cannot use up the memory of a small server. An unknown e-mail is checked against a dummy hash, so every failure costs one hash. A failed attempt is counted before the hash runs and turned into a success afterwards, so parallel guesses cannot slip past the limits.
- **Response headers:** every answer (the SPA and the API) carries `Referrer-Policy: no-referrer` (`src/core/headers.py`), so a link page never leaks its URL; `X-Content-Type-Options: nosniff`, so a stored file is never run as another type; and `X-Frame-Options: SAMEORIGIN` with `frame-ancestors 'self'`, so another site cannot frame the app and trick a signed-in chairman into a click (the app itself may still frame its own documents). The `Content-Security-Policy` lets the client load only from its own origin (`default-src`, `script-src`, `style-src`, `connect-src`, `font-src` `'self'`; fonts also `data:` (the subsets the build embeds), images also `blob:` and a `blob:` worker, for photo previews and compression; `object-src 'none'`, `base-uri` and `form-action` `'self'`): an injected script or a link to an outside script has nowhere to run. The built client has no inline script, no inline style attribute and no `eval`; a change that needs one is a change of this policy first. A file answer carries its own policy (`sandbox`), and the API's documentation pages (`/docs`, `/redoc`, not in prod) keep only `frame-ancestors`. An association's own site (install/Caddyfile, HTTPS on 443) adds `Strict-Transport-Security: max-age=31536000` (one year, without subdomains: the host may be a subdomain of a shared name). The project's own edge does not: it serves HTTPS on another port (8443), and a browser that knows HSTS would send `http://<host>` straight to 443.
- **Request bodies:** the edge limits them per route (docs/API.md section 0, "Request body limits"), and the backend repeats the same table in `src/core/body_limit.py`, so a backend reached directly (local Docker) cannot be made to read a body of gigabytes either: `413 REQUEST_TOO_LARGE` before any route reads it. The photo and document uploads are left to their own checks (`Content-Length` first, a capped read, `FILE_TOO_LARGE`).
- **Client IP:** the per-IP limits use the address uvicorn takes from `X-Forwarded-For` (`--proxy-headers`); an IPv6 address counts by its /64. Spans never carry it: the scrubber also redacts `net.peer.ip`, `net.sock.peer.addr` and `client.address`. Caddy sets that header, and the backend port is published only to Caddy, never to the internet. uvicorn trusts the header only from `FORWARDED_ALLOW_IPS` (default `127.0.0.1`, so a backend reached directly, as in local Docker, uses the real peer address and a client cannot rotate a fake one past the per-IP limits); the deployed compose sets `*`, which is safe only because nothing but the edge can reach that port: each installation has its own edge network that holds the edge proxy and that one backend (docs/DEPLOYMENT.md "Topology", epic E17 H1).
- **Logs:** uvicorn runs without an access log. The reverse proxy keeps its access log off, or excludes `Cookie` and `Authorization`.

### 4.9 The invitation queue (epic E13, task R4a)
Contract: docs/API.md section 7, "The invitation queue"; columns: docs/SCHEMA.md, `auth_invitations.send_due_at`.
- **Why a queue of its own, not `notif_deliveries`:** an invitation e-mail carries a one-time link, and the plain token must never be stored. So the queue holds only "this invitation's e-mail is due", and the link is made at the moment of the send, after the pattern of the dispatcher (docs/ARCHITECTURE.md 3.3).
- **One tick,** in short steps like the dispatcher:
  1. a transaction claims due rows (`FOR UPDATE SKIP LOCKED`, oldest first, at most what the pacing still allows and at most 10), moves their `send_due_at` forward by the lease, adds one to `send_attempts`, makes a new link for each (the older ones stop working) and commits; the plain tokens stay in memory. A row that no longer applies (no active chairman; a tenant's apartment without an owner) is not sent and is looked at again after 3 hours;
  2. then for each e-mail, one after another: it is sent with no transaction open (`send_auth_email`, so the demo-mode rule and the language rule are the same as before), cut off after 30 seconds, and its result is recorded right away in a short transaction, fenced on `send_attempts` and the lease: success clears `send_due_at`, sets `last_sent_at` and `expires_at` and adds an `INVITATION_MAIL` row to `auth_attempts` (what the pacing counts); a refusal (or no answer within the cut-off) adds one to `send_failures` and sets `send_due_at` to the next retry (1, 5, 15, 60 minutes, then every 3 hours), and at 8 in a row clears it: the queue gives up (`FAILED`) until a resend; no working e-mail at all (`not_allowed` in demo mode, `no_channel` without the e-mail plugin) is tried again in an hour and never counts.
- **The lease** (6 minutes) outlasts a whole batch of sends that all run into the 30-second cut-off, so no other run claims and re-links an e-mail that is still being sent. Recording each result at once keeps the window of "sent but not recorded" (a crash; sent again after the lease) to one e-mail.
- **When it runs:** one `InvitationQueue` per app process (`app.state.invitation_queue`), one drain at a time: a loop started with the app, like the clean-up (`AUTH_INVITATION_QUEUE_ENABLED`), every 30 seconds; and right after a request that queued something has committed, as detached work of `BackgroundWork` (so the first e-mail goes out within seconds and the answer never waits for the mail server). A wake-up while a drain runs makes that drain run once more instead of starting another one, so concurrent requests never stack batches over the pacing or fill the detached-work slots that the sign-in e-mails need. A drain takes batches until one comes back short. An installation runs one app process (uvicorn without workers); with several, `SKIP LOCKED` and the fence keep them safe, and the pacing may be exceeded by one batch per process. The tests switch the queue off and run it by hand (`drain_queue`), because they share one database session.
- **Logs and metrics:** `auth_invitation_sent` and `auth_invitation_not_sent` with the invitation id, the attempt and the outcome only (the mail server's error code is in `auth_mail_failed` of `send_auth_email`), and a counter `auth.invitation_mails` by `outcome`: `sent`, `failed` (a mail server that stopped working shows up here), `not_allowed` (demo mode without `AUTH_MAIL_IN_DEMO`) and `no_channel` (no e-mail plugin); the last two wait and never count toward giving up.

### 4.10 Join codes on paper (epic E13, task R4c)
Contract: docs/API.md section 7, "Join codes on paper"; tables: docs/SCHEMA.md section 7.
- `src/modules/auth/join.py`: issuing, cancelling and the two public steps; the chairman's decisions reuse the invitations (`BulkInvitationService.invite_from_join`: a confirmation is an ordinary `OWNER` invitation through the queue, counted against the building limit of R4a). Codes are normalised and hashed like links (`keyed_hash`); using one is a single fenced `UPDATE`.
- **The event** `JoinRequestSubmitted(building_id, request_id, apartment_id, apartment_number)` goes through the after-commit `EventOutbox` (`events.py`); `notifications` turns it into `JOIN_REQUEST_SUBMITTED` for the active chairmen. It carries no personal data.
- **The privacy notice template** lives in `src/modules/auth/privacy_notice/` (`en.md`, `et.md`, with `{association_name}` and `{site_url}`); the building setting `auth.privacy_notice_url` (type `URL`, `src/modules/auth/settings.py`) replaces it with the association's own address.
- **Clean-up:** the hourly loop of 4 also deletes join codes ended more than 30 days ago and join requests older than 30 days, writing an `EXPIRED` decision for each.
- **Observability:** `auth_join_request_submitted` (the request and apartment ids only) and a warning `auth_join_requests_many` when the waiting requests of a building exceed its number of apartments (docs/OBSERVABILITY.md).

### 4.11 Ending owner access (epic E16)
Design: docs/epics/E16_OWNER_CHANGE.md; contract: docs/API.md section 7, "Ending owner access";
tables: docs/SCHEMA.md sections 1, 2 and 7.
- **Ownership of the data:** `property` owns the membership log, the end requests and the
  corrections, and writes every row through `PropertyService` / `MembershipService` in the
  transaction of the change (the actor is passed in). `auth` owns the people endpoints, the rules
  of who may act (pure functions in `policies.py`: parties, absence, the board of one, the windows)
  and the e-mails; it never imports `property` models.
- **One lock:** every change of people takes `lock_people` first, then the rows, so two board
  members, an accepted invitation, the clean-up's erasure and a restore are serialised; eligibility
  is checked again under the lock.
- **The e-mails** (`auth_access_mails`) are claimed, sent and recorded by the invitation queue's
  tick (4.9), with its lease and pacing; the address is read at the moment of sending and never
  stored or logged.
- **The pause:** the hourly clean-up of 4 erases accounts past `core_users.close_due_at` under the
  same lock, after checking again that they are still empty.
- **Privacy:** log rows hold ids and codes only; the board reads subjects by the masked badge rules
  and the acting board members by full name (the AGENTS.md exception); spans and logs carry ids,
  actions and reason codes, never names or e-mails.

## 5. Module `governance` (epic E3)

Design: [docs/epics/E3_GOVERNANCE_VOTING.md](epics/E3_GOVERNANCE_VOTING.md). Tables: docs/SCHEMA.md
section 8. API: docs/API.md section 8.

- **Place:** reads apartments and memberships only through the property services. Only
  `notifications` imports it: the durable event `PollOpened` (stored in the same transaction as
  the opening) and the system-level reads `get_poll_audience`, `get_poll_ref` and `may_answer`
  (section 3.4). Results are a pure function of the electorate snapshot and the ballots
  (`governance/policies.py`), so official decisions (part B) add rules there.
- **Contract with `property`** (system-level, no `CurrentUserDTO`):

| Method | Returns |
| :--- | :--- |
| `poll_electors(building_id, target, owners_only)` | `list[ElectorDTO(user_id, apartment_id)]`: active users with an active membership (an `OWNER` one when `owners_only`) in a targeted apartment of the building, under the shared targeting rule |
| `target_problem_in_building(building_id, target)` | why a poll's target cannot be used (`INVALID_TARGET`), or `None` (section 2) |

- Who may answer for an apartment is checked from the caller's `CurrentUserDTO.memberships` at
  answer time; the snapshot fixes which units exist.

## 6. Building settings (`src/modules/building_settings/`), epic E9

Design: docs/epics/E9_ISSUE_TRACKER.md section 2a. Tables: docs/SCHEMA.md section 9. API:
docs/API.md section 9.

- **Why a module of its own:** every module may need a setting of the association (the issue
  limits now; later the tenant limit, reminder days, the chairman's info header). `property` must
  not learn other modules' rules, so the module `building_settings` owns the store and the API,
  and each module owns its declarations. It was `src/core/building_settings.py` until issue #205
  (section 1); its tables keep the `core_` prefix.
- **Declaring:** a module lists its settings in its own `settings.py` as `IntSetting(key, default,
  minimum, maximum)` or `BoolSetting(key, default)` in a tuple `SETTINGS`; the key starts with the
  module name. The settings module imports these files lazily from a fixed list
  (`_MODULE_SETTING_MODULES`), the same way as the event registry, because each of them imports
  `building_settings.service` for its setting types (an import cycle otherwise). Two declarations
  of one key, or a default out of its own bounds, fail at start-up (`create_app` loads them).
- **Reading:** `await BuildingSettings(session).get(building_id, SPEC)` returns the typed value
  (the stored one if valid, else the default). A module reads its value inside the request that
  needs it; there is no cache, a change applies to the next request.
- **Since when:** `get_with_time(building_id, SPEC)` also returns when the value took effect (the
  row's `updated_at`, `None` for the default), and `BuildingSettings.holds_since(SPEC, building_id,
  moment)` is the same rule as an SQL expression for bulk statements. The chat counts its
  messages from turning it on (section 12). **Invariant:** `update` never touches `updated_at`
  when a value is saved again unchanged.
- **Writing:** only `PUT /api/v1/settings` (the chairman). A module never writes settings.
- **Logs and spans:** a change logs `building_setting_changed` with the key (and the request's
  usual `user_id` and `trace_id`); the values stay in the database.

## 7. Module `issues` (epic E9)

Design: docs/epics/E9_ISSUE_TRACKER.md. Tables: docs/SCHEMA.md section 10. API: docs/API.md
section 10.

- **Place:** reads users, apartments, memberships and badges only through the property services
  (`get_masked_author_badges` for the board's reporter badge, `list_apartments` for the
  entrances) and its settings through `BuildingSettings` (section 6). Only `notifications`
  imports it: the durable events `IssueReported`, `IssueStatusChanged` and `IssueMerged` (stored
  in the same transaction as the change) and the system-level reads of section 3.4.
- **Rules as pure functions** in `issues/policies.py`: which statuses are open or ended, who sees
  an issue, the limit check and the retry time, so the board's transitions (task I2) add rules
  there.
- **Limits:** counted per apartment from `iss_issues` (no separate counter); a transaction-scoped
  advisory lock on the apartment serializes concurrent reports.

## 8. Module `maintenance` (epic E10)

Design: docs/epics/E10_MAINTENANCE_CALENDAR.md. Tables: docs/SCHEMA.md section 11. API:
docs/API.md section 11.

- **Place:** reads users and badges through the property services (`AuthorBadgeService.get_named_author_badges` for the
  log), validates the notice target through `CommunicationService.notice_target_problem` (task
  M1), and in task M2 publishes posts through `CommunicationService` as a current board member.
  Only `notifications` imports it (task M3): the event `MaintenanceTaskDue` and
  `get_occurrence_ref`.
- **Rules as pure functions** in `maintenance/policies.py`: month arithmetic with day clamping,
  always from the anchor date; the next occurrence after done or skip (the first schedule date
  after both the planned and the done date, found in closed form with a bounded correction); the
  shown state; the period and lead-time bounds.
- **Time:** due dates are calendar dates in `INSTANCE_TIMEZONE`; "today" is the local date of
  now, so a change of daylight saving time never moves them.
- **The publisher** (`maintenance/publisher.py`, task M2) is a background loop like the
  notifications scheduler: `Publisher.tick(now=None)` every 10 minutes, only 09:00-21:00 local
  time, switched by `MAINTENANCE_PUBLISHER_ENABLED`. It reads the candidates once, then handles
  **one task per transaction** (`transaction(session)` with `session_outbox`): the task row is
  locked `FOR UPDATE SKIP LOCKED`, the occurrence checked again, the posts written through
  `CommunicationService.create_post` / `add_comment` as a current board member
  (`ProfileService.get_current_user`, `users_with_roles`), and the events stored with the
  change. It never uses a savepoint around a write that adds an event: a rolled-back savepoint
  would drop the stored event row while the in-memory event would still be published.
- **Events:** `MaintenanceTaskDue` (`task_id`, `occurrence_id`, `building_id`, `due_date`,
  `overdue`, `reminder_number`) after each publication and reminder, for task M3.

## 9. Module `meters`: monthly periods

API: docs/API.md section 2 ("Monthly periods and which month a reading belongs to").

- **The period opener** (`meters/opener.py`) is a background loop like the maintenance
  publisher: `PeriodOpener.tick(now=None)` every 10 minutes and once at start-up, switched by
  `METERS_PERIOD_OPENER_ENABLED`. For every building (`BuildingService.reading_deadlines`, a
  system-level read without `CurrentUserDTO`) it opens the period of the current local month in
  its own transaction: `INSERT … ON CONFLICT (building_id, period_code) DO NOTHING`, so two
  processes or two ticks open it once, and only the one that inserted it stores the event
  `ReadingPeriodOpened` (`period_id`, `building_id`, `period_code`, `due_date`; nobody
  subscribes, it is the record). It never fills in missed months.
- **The month of a resident's reading** is a pure function, `policies.submission_target`, of
  now, the previous month's period (status and `due_date`) and whether the meter already has a
  reading for it or later. `ReadingSubmissionService` evaluates it after taking the period and meter locks,
  so a concurrent status change or a second submission sees the result of the first.
- **Time:** months are local months of `INSTANCE_TIMEZONE`; "now" comes from `service/store._now()`
  (through `ReadingStore.now()`), which tests replace.

## 10. File storage (`src/modules/files/`, `src/core/images.py`), epic E11

Design: docs/epics/E11_FILE_STORAGE.md. Table: docs/SCHEMA.md section 12. API rules: docs/API.md
section 12. Settings: docs/DEPLOYMENT.md "Uploaded files".

- **A port in the module `files`** (`src/core/files.py` until issue #205; its tables keep the
  `core_` prefix): `FileStore` stores, lists, serves and deletes files; its default disk is
  `LocalDisk(FILES_DIR)` (`app.state.file_disk`, tests use a temporary directory). An S3 disk can
  come later as a plugin. Modules own the routes (`POST /issues/{id}/photos`, ...): there is no
  general `/files/{id}`. A module checks its own rules first (a file of something the caller may
  not see is 404), then calls the store with the `purpose` and `owner_ref` it expects; a file of
  another purpose, owner or building is "not found" to the store too.
- **Uploads are raw request bodies** (`Content-Type` of the file), not multipart forms, so the
  session, the rights, the limits and the quota are checked before the first byte is read.
  `declared_length` refuses a request without `Content-Length` (411) or above the route's cap
  (413) before reading, and `read_body` stops reading at the cap (a client that goes away is
  `400 UPLOAD_INTERRUPTED`, not a server error). The request's transaction is committed before
  the body is read, so a slow upload never holds a database connection.
- **Photos** (`images.py`): only JPEG of at most 2560 px on either edge is accepted. Before Pillow
  sees the bytes, `check_structure` walks the markers to the end of the image and refuses more
  than 64 segments before the first scan or 256 in all, more than 512 KB of metadata and more than
  32 scans (a progressive JPEG with thousands of repeated scans would decode for minutes). A colour
  profile above 64 KB is not opened: the colours stay as they are. Only the JPEG decoder is opened, the size comes from
  the header before decoding, a colour profile is converted to sRGB, the orientation is
  applied, all metadata is dropped and the photo is written as WebP (1920 px display, 320 px
  preview). The work runs in a worker thread behind a semaphore of one with a short queue (429
  when it is full), like the password hashes of E7; at most a few bodies are received at once.
- **Quota and limits** (per building): photos may not use the last 20% of `FILES_QUOTA_MB`;
  documents may use everything except the reserve for official votes (5% of the quota, at least
  100 MB, at most 20%). A
  route's cap is reserved in memory while its body is read (the backend is one process), and the
  final check runs again under a transaction-scoped advisory lock on the building
  (`core:files:<building_id>`) when the row is inserted, so parallel uploads cannot overshoot.
  Each user stores at most `FILES_USER_MB_PER_DAY` a day. The quota counts live files; deleted
  ones not yet purged may use at most the room of their class (photos, documents) once more. At most 16 bodies are received at once
  and 2 of one account, each within 3 minutes (408), so one account cannot block the uploads of
  everyone. Uploads stop when the disk of
  `FILES_DIR` has less than `FILES_MIN_FREE_MB` free.
- **Demo mode:** uploads are refused (403 `UPLOADS_DISABLED`) unless `FILES_IN_DEMO` (only for
  `ENVIRONMENT` local, dev or test; on for dev in `deploy/environments/dev.env`), which also caps the quota at
  `FILES_DEMO_QUOTA_MB` and the retention at `FILES_DEMO_RETENTION_HOURS`.
- **Deleting:** a delete marks the row and hides the file; 14 days later the janitor erases the
  blob and then the row. The operator command `src.modules.files erase-deleted` erases them at
  once, in batches under the janitor's lock; it gives up the 14 days in which an older database
  dump still finds its files (docs/CONTRACT.md section 5).
- **The `files-janitor` loop** (hourly, after the pattern of `auth/cleanup.py`): marks files past
  `delete_after`, erases what is past `purge_after` (at most 500 blobs a round, each blob and
  then the rows, while its transaction still holds the lock),
  empties old files from `tmp/` (all of it at startup); weekly it removes blobs without a row
  (older than a day), logs rows without a blob as `file_blob_missing` and re-hashes a sample
  (`file_blob_corrupt`). Several processes never mark or erase at once (`pg_try_advisory_xact_lock`,
  held until the erased rows are deleted); the temporary files and the weekly comparison run
  after it, as they touch nothing a round writes.
- **Startup:** `create_app` creates `blobs/` and `tmp/`; the lifespan empties `tmp/` and refuses
  to start when `FILES_DIR` is not writable (a deploy then rolls back). Emptying `tmp/` never
  happens at import, so a one-off command in the running container cannot break an upload.
- **Usage and alerts** (task F4): `GET /api/v1/files/usage` (core router, the chairman and the
  board). When a stored file brings a building to 70% or 90% of its room for files (the quota
  minus the votes reserve) or of its room for photos, whichever is fuller, so both fire before
  uploads are refused, the store inserts a
  `core_file_alerts` row and adds the durable event `StorageUsageHigh` (`src/modules/files/events.py`)
  to the request's outbox; `notifications` turns it into `STORAGE_ALMOST_FULL` for the chairman
  and the board. The janitor deletes the row when the usage is 10 points below the threshold,
  so a later rise is told again.
- **Privacy:** the store never returns `created_by_user_id`; logs and spans carry the file id,
  the purpose and sizes, never a file name or content.

## 11. Module `documents` (epic E11, task F3)

Design: docs/epics/E11_FILE_STORAGE.md section 1a. Table: docs/SCHEMA.md section 13. API:
docs/API.md section 13.

- **Place:** owns `doc_documents`; the PDF goes through the core `FileStore` (purpose
  `document`, owner = the document). Users, roles and badges come from the property services. No
  other module imports it, and it publishes no events.
- **Rules as pure functions** in `documents/policies.py`: who sees an audience, who uploads into
  it, who edits and who deletes.
- **Uploads are streamed to disk:** a PDF (at most 20,000,000 bytes) is written to `tmp/` while it
  is counted and hashed, must start with `%PDF-`, is never parsed, and is renamed into place;
  it is served only as an attachment, so a browser never renders it inside the app.
- **Quota:** documents use the documents class of section 10 (everything except the reserve for
  official votes); the daily limit per user applies to photos only (documents are uploaded by
  staff and bounded by the quota).

## 12. Module `chat` (the building chat, issue #142)

Table: docs/SCHEMA.md section 14. API: docs/API.md section 14.

- **Place:** owns `chat_messages` and the setting `chat.enabled` (`chat/settings.py`). Who takes
  part comes from `CurrentUserDTO` (memberships, building role); badges from
  `AuthorBadgeService.get_masked_author_badges`. No other module imports it; it publishes no events
  and sends no notifications.
- **Rules as pure functions** in `chat/policies.py`: who takes part, the visible window, the rate
  limits.
- **Order without gaps:** a message is inserted under a transaction-level advisory lock of its
  building, so ids are assigned and committed in one order and a client polling with `after`
  never skips a message that commits late. The same lock makes the rate limits exact.
- **The window is enforced twice:** every read filters by "younger than 2 hours and written
  since the chat was last turned on", and the purge loop (`chat/purge.py`, every minute under
  `pg_try_advisory_xact_lock`) deletes the rest. Turning the chat off therefore hides its
  messages at once, without the settings code knowing about the chat.
- **No text outside the table:** no log line, span attribute or error message carries a
  message's body.
- **No push channel:** clients poll (docs/FRONTEND_GUIDE.md section 20); a poll is the usual
  authentication, the setting and one indexed query on `(building_id, id)`; badges are resolved
  only when there are new messages.
- **Quiet logs:** a successful poll (`GET /api/v1/chat`, `GET /api/v1/chat/messages`, status 200)
  writes no `http_request` line (`core.telemetry.quiet_when_ok`), so polling never pushes the
  other logs out of the rotated container log; errors and every other route are logged as
  before.

## 13. Building register providers (epic E12, tasks X1 and X2)

Design: docs/epics/E12_EXTERNAL_BUILDING_DATA.md. Table: docs/SCHEMA.md section 2
(`property_building_registry`). API: docs/API.md section 1 ("Building register facts").

- **Contract:** `BuildingRegistryProvider` in `src/plugins/registry.py`: `country_code`,
  `schema`, `valid_code(code)` (the form of a building id, checked before any request),
  `search(query) -> list[RegistryCandidate]`, `fetch(code) -> <country block>` and
  `certificate_valid_until(block) -> date | None` (pure, no request) and, since E13 R3 (the
  apartment list proposal X3), `apartment_draft(block) -> ApartmentDraft` (pure, no request): the
  parts of kind apartment with their number, area and floor, plus the parts it left out and why
  (non-residential, common, no usable number), never data of a person.
  A country plugin (`src/plugins/countries/<iso>/building_registry.py`, enabled as
  `countries.<iso>.building_registry`) registers one provider per country. The block is a typed
  pydantic model of the country (`src/plugins/countries/<iso>/facts.py`); `registry.py` exposes
  the union of all blocks (`RegistryFacts`), so the OpenAPI contract is the same whichever
  plugins are enabled. Errors are `RegistryUnavailable` and `RegistryBuildingNotFound`, without
  provider text. With a second country, `RegistryFacts` becomes a discriminated union by
  `country_code` (the import of the Estonian model in `registry.py` is the one-country form).
- **Storage is the core's:** module `property` stores the proposal and the accepted block
  (`property/registry.py`); the plugin has no database access.
- **Outbound requests** (`src/plugins/outbound.py`): only the hosts the provider declares, https
  only, no redirects, one 10 s deadline for the whole exchange, `Accept-Encoding: identity` and a
  response cap of 5 MB counted on the raw stream, a generic User-Agent
  (`apartment-association-platform`) without data of the association or the user, and no
  query strings in logs (httpx request logs are silenced in `src/core/telemetry.py`). Tests swap in
  an `httpx.MockTransport`; no test reaches the network. The notification channels use it too:
  Telegram through `post_json`, WebPush through `post_status`, which reads only the status of the
  push service's answer, never its body.
- **Never personal data:** the country block has no field for a person; the provider drops such
  fields of the register while mapping (Estonia: docs/external_providers/ee/building_facts.md).
- **The chairman decides:** a lookup is always started by the chairman, never by a timer (X5 adds
  the refresh); residents see a block only after it is accepted.
- **Daily quota (S-10):** `REGISTRY_CALLS_PER_DAY` calls per installation and UTC day, counted
  in `property_registry_calls` and **committed before the outbound call**, so a failing call
  still counts and no transaction stays open while the register answers.
- **Certificate reminder (X2b, #148):** the provider tells the core the validity of a block's
  energy certificate (`certificate_valid_until(block)`); the loop `property/registry_watch.py`
  (`REGISTRY_WATCH_ENABLED`, every 6 hours, under `pg_try_advisory_xact_lock`) reads the accepted
  blocks, never the register, and publishes the durable event `EnergyCertificateExpiring` at 180
  and 30 days before and on the day; `notifications` turns it into
  `ENERGY_CERTIFICATE_EXPIRING` for the chairman and the board.

## 14. The installation marker (`src/core/instance/`), epic E13 task R1

*Data: docs/SCHEMA.md section 6 (`core_instance`). Operations, settings and reason codes:
docs/DEPLOYMENT.md "Demo mode and the installation marker". Background: docs/BACKLOG.md B-4,
security backlog S-7.*

- **What it protects against:** the backend starting on the database or the files of another
  installation (a backup restored into the wrong one, a wrong `DATABASE_URL`, a files directory
  mounted for another environment), demo mode switched on over a real association's data,
  where anyone could act as its chairman, and a real installation started on the fictitious
  people of a demo.
- **A startup step, not a request check:** every rule runs first, reading only, before the
  migrations (`python -m src.core.startup migrate`, epic E17 H5), so the data of another
  installation are never migrated; the full check, `python -m src.core.instance`, runs in
  `entrypoint.sh` between the migrations and the seed, like them before the server starts. A
  refusal ends the start-up with exit code 10; a deploy meets it in its migration step and stops
  before the new release starts. The app itself (`create_app`,
  the tests) never reads the marker.
- **Infrastructure of `src/core`:** it imports no module (section 1), so it asks whether
  `core_files` has a row with a plain SQL query, not through the model of `files`. The seed reads the marker and never
  seeds a database marked as a real installation.
- **The first start writes, later starts compare:** the marker is written once, under
  `pg_advisory_xact_lock`, in the transaction that checks it; the file `FILES_DIR/INSTANCE` is
  written (atomically, by a rename) before that transaction commits, so a crash in between
  leaves a file that the next start accepts.
- **No personal data:** the marker holds an id, a flag and a time; the log line of a refusal holds
  a reason code and, for a mismatch, the installation id found (only when it is a valid id), never
  other data.

## 15. Filling the building (`src/app/filling/`), epic E13 tasks R3, R3b and R7

Design: docs/epics/E13_ROLLOUT.md section 6a. Commands and endpoints: docs/API.md section 1
("Filling the building of a new installation", "Setting up the building in the app").
- **One core for every front end:** `src/app/filling/` checks a full list of apartments and
  meters (`BuildingLayout`) and writes it in one transaction. The operator commands
  (`python -m src.app.filling building-template | import-building`) are its first front end;
  the setup wizard's chairman endpoints (`src/app/filling/router.py`, `/api/v1/setup`, R7) the
  second, without new rules. Problems carry a stable code next to their English text, so each
  front end words them its own way. The server keeps no wizard draft: the browser sends the
  whole list.
- **Through the services, not the tables:** unlike `src/app/seed.py`, it writes only through
  new creating methods of the services (`BuildingService` for apartments, `MeterDeviceService` for
  meters) on one shared session, so each module keeps its own rules. It sits in `src/app`
  (the assembly layer, section 1) because it uses both, and `meters` already depends on `property`.
- **The draft** comes from the register provider (`apartment_draft`, section 13) or from a count;
  the template (CSV) is only a transport between the draft and the chairman, and the import
  parses it into the same `BuildingLayout`.
- **No personal data:** apartments and meters only; output and logs carry row numbers and counts.
- **A meter without a start (R3b):** `meters_devices.initial_value` may be `NULL`; module
  `meters` then takes the first reading's `previous_value` from the request or starts the meter
  with it, and records the origin in `meters_readings.previous_origin` (docs/API.md section 2).

## 16. Rules for every AI capability (epic E15)

Design: docs/epics/E15_AI_TRANSLATION.md. A *capability* is one narrow task a language model does
for the platform: the translation of user content (section 18) is the first, reading a meter from
a photo (E6) the next candidate. Every capability keeps these rules:
1. **Its input is only something already stored that the caller may read** (a record, a stored
   file), loaded by the server through the owning module's read method. No endpoint takes a text
   or a file "for the AI".
2. **A narrow task:** its instruction in code (in English, with a `prompt_version`), an answer
   schema, and checks of the answer in the feature module. **There is no general "complete this
   prompt" method** in any protocol, plugin, gateway or endpoint: this is what keeps the server
   from becoming a proxy to the provider.
3. **A quota in the capability's own unit**, charged before the call through `AiGate`
   (section 17); a failed call still counts, a cached answer never does.
4. **Off by default, twice:** a provider plugin offering the capability, and the chairman's
   building setting of the feature module.
5. **The answer is a suggestion or a translation, never an action:** nothing is stored or sent in
   a person's name without that person's confirmation.
6. **Nothing of it in logs, spans or errors:** neither the input, nor the answer, nor the
   provider's text. Counters carry the capability and a result code only.
7. **A new capability** is a member of `Capability`, a `Protocol` with its field on `AiProvider`
   and an accessor of `PluginRegistry` (`src/plugins/registry.py`), its instruction in the
   provider plugin, an endpoint in the gateway protocol, its unit (`UNITS`) and server switch
   (`SWITCHES` and an `AI_<CAPABILITY>_ENABLED` setting), and a migration that adds it to the
   `capability` checks of the `ai_*` tables (`CAPABILITY_CHECK`). The quotas, the counters and
   the code of `AiGate` do not change. Guard tests fail while one of these places is missing.

## 17. Module `ai` (the AI layer, epic E15 task T1)

Tables: docs/SCHEMA.md section 15. Settings: docs/DEPLOYMENT.md, "AI providers".
- **Capabilities:** `Capability` (`TRANSLATION`) in `src/plugins/registry.py`, which plugins
  share; the unit of each (`CHARACTERS`) in `ai/schemas.py`. The contracts are `typing.Protocol`s
  in `src/plugins/registry.py`:
  `TextTranslation.translate(fields, target_locale) -> TranslationResult`. Every result carries
  `AiUsage` (units, tokens in and out, model, prompt version) for the counters.
- **One AI provider** (`AiProvider`: `name`, `capabilities`, and the implementations) is
  registered by a plugin (`common.ai_google`, later `common.ai_gateway`); a second one fails at
  start-up. The registry has one accessor per capability (`text_translation()`), which returns
  the implementation or `None`; `ai_capabilities()` lists what the provider offers.
- **`AiGate`** (`ai/service.py`), the only way a feature module reaches the provider:
  `available(capability)` (a provider offers it and `AI_<CAPABILITY>_ENABLED` is on), and
  `await gate.run(user_id, capability, units, limits, call)`, which charges the quota
  (docs/SCHEMA.md section 15) on the request's session and commits it before the call (the
  caller has no unsaved changes then), so a failed call still counts and no transaction stays
  open while the provider answers; then it takes a slot of the installation's semaphore
  (`AI_MAX_CONCURRENT_CALLS`), applies the deadline (`AI_TIMEOUT_SECONDS`), makes `call` and
  turns a provider failure into `503 AI_UNAVAILABLE`. `failed_check(capability, usage)` counts an
  answer the feature module refused and returns the same 503. The limits
  (`AiLimits`: calls per user per hour, units per user per day, units per installation per month,
  `None` for no monthly limit; the month is counted either way)
  come from the feature module's settings, so each capability has its own.
- **Errors:** `429 RATE_LIMITED` with `capability`, `reason` (`USER_HOURLY`, `USER_DAILY`,
  `INSTALLATION_MONTHLY`), `retry_after_seconds` and `Retry-After`; `503 AI_UNAVAILABLE`. A plugin
  raises `AiProviderError(code)` with a machine code only (`UNREACHABLE`, `BAD_STATUS`,
  `REFUSED`, `BAD_ANSWER`, `BAD_REQUEST` for a call the plugin cannot make), never the
  provider's text; the gate adds `TIMEOUT`. `run` itself refuses a capability that is not
  available (503), so a feature module cannot skip the server's switch.
- **The janitor** (`ai/janitor.py`, `AI_JANITOR_ENABLED`, hourly under
  `pg_try_advisory_xact_lock`) deletes the per-user usage older than 2 days.
- **Observability:** the log line `ai_call` (capability, result code, units, tokens, duration;
  never text) and the counters `ai.calls{capability, result}` and `ai.units{capability}`.
- **Shared text helpers** in `src/core/text_masking.py`: `mask(fields)` replaces e-mail addresses,
  phone numbers, IBANs, personal codes and links (bare domains too) by placeholders `⟦n⟧` and
  returns the map to restore them; `has_contact(text)` finds the same in an answer;
  `numbers(text)` is the multiset of digit groups for the check of an answer. Any text capability
  uses them.

## 18. Module `translation` (epic E15 task T2)

Table: docs/SCHEMA.md section 16. API: docs/API.md section 15.
- **Sources:** `translation/sources.py` holds a table keyed by `EntityType` (`POST`, `COMMENT`,
  `ISSUE`, `POLL`); each entry calls the owning module's public read method
  (`CommunicationService.translatable_post` and `translatable_comment`,
  `IssuesService.translatable_issue`, `GovernanceService.translatable_poll`), which applies the same
  visibility as that module's `GET` and returns a `TranslatableText` (the fields, whether the caller
  wrote it). The DTO lives in `src/core/translatable.py` so the modules of the content do not depend
  on `translation`. A test checks that every member has a source.
- **The order of a request** (`TranslationService.translate`): the switches (server, building
  setting `translation.enabled`); the source (`404 SOURCE_NOT_FOUND`); own content (`403`); the
  length rules (`422`); the hash; `same_language` for a clear case (Cyrillic for `ru`) without a
  call; the cache; the single flight (below) and the cache again; masking; `AiGate.run` with the
  characters of the masked fields; the checks of the answer (`translation/policies.py`: same keys,
  no empty field, the same placeholders, no link or contact added (every one of the source is a
  placeholder), the same numbers, length 0.3-3x); a language the provider reports outside `en`,
  `et`, `ru` becomes `other`; unmasking; storing the row and deleting the entity's rows with another
  hash.
- **Single flight in the process:** an installation is one process (docs/PERFORMANCE.md), so
  requests for the same cache key wait for the first one in memory (`translation/flight.py`)
  and then read its row. A follower ends its read transaction before it waits, so no database
  connection is held during the call; when the provider failed the leader (503), its followers
  answer the same without a call of their own. Should two processes ever
  translate the same key, the second insert is ignored (`ON CONFLICT DO NOTHING`).
- **The instruction** (`prompt_version` `t1`) is the provider plugin's, in English, one for every
  target language; the module sends the fields as JSON data, never inside the instruction.
- **The janitor** (`translation/janitor.py`, `TRANSLATION_JANITOR_ENABLED`, hourly under
  `pg_try_advisory_xact_lock`) deletes rows older than `AI_TRANSLATION_CACHE_DAYS`.
- **Privacy:** only the translatable fields are sent; never names, badges, apartments or the user
  id. No text or translation in logs, spans or errors.

## 19. The statistics of an installation (`src/app/stats/`), task stats/1

- **Where:** the assembly layer, because the numbers come from many modules. `src/app/stats`
  asks each module through its public service for its own counts: `usage_counts` of a UTC month
  (meters, issues, communication, governance, documents, files, maintenance), `account_counts`
  (property and auth), `translation_usage` (ai) and `stored_file_count` (files); and the core for
  the database size, `outbox_counts` and the counters of `core_usage_months`. No module reads
  another's tables, and two modules never name the same field. The operator command is
  `python -m src.app.stats` (docs/API.md section 17, docs/CONTRACT.md section 5).
- **One UTC month:** `UtcMonth` of `src/core/months.py` (a pure value, no database) is the month
  of every count, and the AI quota's month is taken from it too, so `ai_usage_months` and the
  statistics never disagree.
- **Counters where no row stays:** an e-mail is counted by the e-mail channel itself. After the
  plugins load, the app and the operator commands call `PluginRegistry.count_email` with a
  counter of `src/core/usage.py`, and the registry then hands out the e-mail channel wrapped, so
  every sender (notifications, auth) is counted without knowing it. The count runs as a task of
  its own after the attempt, never inside the send: a slow database cannot turn an e-mail the
  server accepted into a timeout of the sender. At most 100 counts wait at once; beyond that a
  count is dropped and logged, so a stalled database never piles up tasks. An operator command
  waits for its counts (`PluginRegistry.counted`) before it ends, and the app at shutdown for at
  most 5 seconds, before it closes the database. A chat message adds to its counter in the
  transaction that stores it.
- **Privacy:** counts only. A module's count returns named integers and nothing else; a test
  checks that the output carries no id, address or text.

## 20. The operating mode (`src/core/operating/`), backend task 003

Read-only and the maintenance notice of an installation (docs/API.md section 18, docs/CONTRACT.md
section 8). One row of `core_operating_mode`, changed only by the operator commands; the app
reads it before it serves (it does not start without it) and every 2 seconds into one cache per
process, which the request check and the loops read, never the database.

- **Writes:** `ReadOnlyMiddleware` refuses every request but `GET`, `HEAD` and `OPTIONS` with
  `503 READ_ONLY` before any route runs, except `ALLOWED_IN_READ_ONLY` (signing in and out, the
  translation of what people read). A route that must keep working in read-only joins that list,
  and a test checks that every entry names a route of the app.
- **Every background loop declares what it does in read-only:** its name is in
  `PAUSED_IN_READ_ONLY` (it creates data, sends messages, or deletes what cannot come back, such
  as an account or a file on the disk: it skips its pass while `writes_paused()`, and still
  beats) or in `RUNNING_IN_READ_ONLY` (it deletes only caches, data that is never in a backup
  (the chat), or published domain events a year old; or it relays events or checks health). A new loop joins one of them; a test fails for a loop
  in neither, and for a paused loop that never asks `writes_paused()`.
- **Backups never carry it** (`--exclude-table-data`), so a restore starts writable.


## 21. The management pulse (`src/app/pulse.py`), backend task 010

One endpoint (docs/API.md section 19) that counts what waits for the chairman and the board
across modules `auth`, `maintenance` and `files`. It lives in the assembly layer, like the
statistics of section 19, and reads each module only through the `pulse` of its public service
(`auth.service.pulse`, `MaintenanceService.pulse`, `FileStore.pulse`). Each `pulse` takes the
caller, refuses a role its list refuses (auth's `pulse` turns that refusal into `null`), and
counts by the rule of the list it stands for, with the same code (the end-request actions, the
connection summary, the maintenance `state` filter, the storage alerts' thresholds). It returns
counts only, never a list or personal data. A new block joins with a `pulse` of its module, not
with a query of the assembly layer.

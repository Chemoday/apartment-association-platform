# Database Schema Specification (PostgreSQL 16 + SQLAlchemy 2.0)

All tables use `UUID` primary keys (`uuid4`), UTC timestamps (`TIMESTAMPTZ`), and module-prefixed table names to maintain strict logical boundaries inside a single PostgreSQL database.

## 1. Users & Identity Providers (tables `core_*`: `core_users` owned by module `property`, `core_user_identities` by `auth`)

> **Ownership rule:** the `core_users` and `core_user_identities` tables keep the `core_` prefix because every module references users by FK, but their SQLAlchemy models live in their owning modules (`User` in `src/modules/property/models.py`, `UserIdentity` in `src/modules/auth/models.py` since A5), as listed in `src/app/models_registry.py`. `src/core/` holds no domain models. Other modules never import these models: they read users only through DTOs: `CurrentUserDTO` from `get_current_user` (`src/core/security.py`) or the property services (docs/ARCHITECTURE.md section 2), such as `AuthorBadgeService.get_masked_author_badge`.

### Table: `core_users`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Internal user ID |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL, INDEX` | Building the user belongs to. `building_role` applies to this building, and it is the source of `CurrentUserDTO.building_id` (also for staff without an apartment membership) |
| `email` | `VARCHAR(255)` | `UNIQUE, NULLABLE` | Email (optional for offline/PIN-only elderly residents). Stored in canonical form (trimmed, NFKC, lower case), so the unique index is case-insensitive; a migration lower-cases the existing rows and stops if two collide. `NULL` after an account is closed |
| `full_name` | `VARCHAR(255)` | `NOT NULL` | Real name (NEVER exposed raw in forum APIs or telemetry logs). Entered by the person at registration; `"Former resident"` after the account is closed |
| `phone` | `VARCHAR(50)` | `NULLABLE` | Emergency contact phone (visible only to Chairman/Board), in E.164 form with the country code (`+37257654321`, see docs/API.md "Phone numbers"); migration 036 converted the existing rows and set the invalid ones to `NULL`. `NULL` after the account is closed |
| `locale` | `VARCHAR(5)` | `NULLABLE, CHECK IN ('et', 'ru', 'en')` | Language of notifications sent outside the app. `NULL` = the instance default `DEFAULT_LOCALE` |
| `building_role` | `VARCHAR(32)` | `NOT NULL, DEFAULT 'USER'` | Enum: `CHAIRMAN`, `BOARD`, `ACCOUNTANT`, `USER` |
| `is_active` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Account status. `false` only for a closed account (there is no reversible deactivation) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Creation timestamp |
| `last_active_at` | `TIMESTAMPTZ` | `NULLABLE` | Epic E16: the last sign-in or token refresh of a staff account (`CHAIRMAN`, `BOARD`, `ACCOUNTANT`), written by `auth` through `PropertyService` at most once a day; `NULL` for residents. Decides whether a chairman is absent (older than 30 days; `NULL` is not absent). Set to `NULL` when the account closes. Personal data (when a person used the app): never logged |
| `close_due_at` | `TIMESTAMPTZ` | `NULLABLE` | Epic E16: set when someone else's end left the account with no membership and no staff role; the auth clean-up erases the account after it ("Closing", docs/API.md section 7) unless a restore or a new membership cleared it first |

### Table: `core_user_identities`
*(Decouples authentication from user profile; ready for Estonian Smart-ID / Web eID / Magic Links without storing raw `isikukood` in plain text.)* Owned by module `auth` since A5 (model in `src/modules/auth/models.py`; migration 011 adds `created_at` and `requires_link_sign_in`, section 7). For `provider = 'password'`, `subject_hash` is the keyed HMAC (`AUTH_HASH_SECRET`) of the user id and `secret_data` the encoded Argon2id hash; future eID providers store the keyed HMAC of the personal code. All rows of a user are deleted when the account is closed.
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Identity record ID |
| `user_id` | `UUID` | `FK(core_users.id), INDEX` | Linked user |
| `provider` | `VARCHAR(50)` | `NOT NULL` | `'password'`, `'pin_token'`, `'ee_smart_id'`, `'ee_id_card'` |
| `subject_hash` | `VARCHAR(128)` | `NOT NULL, INDEX` | Keyed HMAC-SHA-256 of the identifier (e.g. of `"EE:3850101xxxx"`) |
| `secret_data` | `VARCHAR(255)` | `NULLABLE` | Argon2id password hash (encoded, with its parameters) |
| `UNIQUE` | `(provider, subject_hash)` | | Prevents duplicate external identities |

---

## 2. Module: `property` (Building, Apartments & Privacy-Aware Memberships)

### Table: `property_buildings`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Building ID |
| `name` | `VARCHAR(255)` | `NOT NULL` | e.g., `"KÜ Sõpruse pst 12"` |
| `registry_code` | `VARCHAR(20)` | `NULLABLE` | Association's code in the commercial register (e.g., `"80123456"`) |
| `address` | `VARCHAR(500)` | `NOT NULL` | Physical address |
| `country_code` | `VARCHAR(2)` | `NOT NULL, DEFAULT 'EE'` | ISO country code for active country plugins |
| `reading_deadline_day` | `INTEGER` | `NOT NULL, DEFAULT 4` | Day of next month until readings are open (e.g., `4`) |

### Table: `property_apartments`
*(An "apartment" is an object of ownership of any kind: an apartment, a parking space or a garage, epic E14. Each is an apartment ownership of its own, with its own share and vote.)*

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Apartment ID |
| `building_id` | `UUID` | `FK(property_buildings.id)` | Parent building |
| `kind` | `VARCHAR(32)` | `NOT NULL, DEFAULT 'APARTMENT'`, `CHECK ck_property_apartments_kind` | `APARTMENT`, `PARKING` or `GARAGE` (migration 037) |
| `number` | `VARCHAR(32)` | `NOT NULL` | The number as the chairman typed it (e.g., `"14"`, `"14A"`, `"P-2"`) |
| `entrance` | `INTEGER` | `NULLABLE`, no default | Entrance / stairwell number (for targeted emergency alerts); always `NULL` for another kind than `APARTMENT` |
| `floor` | `INTEGER` | `NULLABLE`, no default | Floor number; may be negative for another kind (an underground parking is floor -1) |
| `riser_group` | `VARCHAR(50)` | `NULLABLE` | Plumbing riser identifier |
| `area_m2` | `NUMERIC(8, 2)` | `NULLABLE` | Heated area in m² (prepared for Phase 2 Billing); optional for another kind |
| `on_paper` | `BOOLEAN` | `NOT NULL, DEFAULT false` | Marked by the chairman as worked on paper (epic E13 R4b, migration 033); shown in the connection overview (docs/API.md 7) and set through `BuildingService.set_on_paper` |
| `CHECK` | `ck_property_apartments_kind_fields` | | An `APARTMENT` has an entrance, a floor and an area; another kind has no entrance |
| `UNIQUE` | `(building_id, kind, number)` | | `uq_property_apartments_building_kind_number`: the number is unique per building and kind, so "Apartment 1" and "Garage 1" both exist |

Migration 037 (epic E14 K1) added `kind` (existing rows became `APARTMENT`), made `entrance`, `floor` and `area_m2` nullable without the default of 1 (an object written without them never becomes "entrance 1, floor 1"), added the check of the fields by kind and replaced `UNIQUE (building_id, number)`. Its downgrade refuses while an object of another kind exists.

### Table: `property_memberships`
*(Models hierarchy inside an apartment: Owner vs. Tenant/Resident + Privacy Display Settings)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Membership ID |
| `apartment_id` | `UUID` | `FK(property_apartments.id), INDEX` | Target apartment |
| `user_id` | `UUID` | `FK(core_users.id), INDEX` | Linked user |
| `relation_type` | `VARCHAR(32)` | `NOT NULL` | Enum: `OWNER` (Apartment Admin), `TENANT`, `RESIDENT`. `OWNER` and `TENANT` exist for every kind of object; `RESIDENT` for apartments only (`MembershipService.open_membership` refuses another kind) |
| `can_submit_readings`| `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Allowed to submit water/utility readings |
| `can_view_bills` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Allowed to see apartment invoices |
| `can_vote` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | `TRUE` only for `OWNER` |
| `privacy_display_mode`| `VARCHAR(32)`| `NOT NULL, DEFAULT 'APARTMENT_ONLY'` | Enum: `APARTMENT_ONLY`, `INITIALS`, `FULL_NAME` |
| `started_at` | `TIMESTAMPTZ` | `NOT NULL, DEFAULT now()` | When the membership started; reopening an ended membership sets it to now. API `since`. The migration fills existing rows with the time of the migration |
| `ended_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when the membership ends (a tenant replaced or removed, a flat sold, an account closed). Every membership query filters `ended_at IS NULL` (docs/ARCHITECTURE.md 4.3); an ended membership is reopened, not duplicated, when the person is invited to the same apartment again |
| `UNIQUE` | `(apartment_id, user_id)` | | One membership record per user per apartment |

### Table: `property_membership_log` (epic E16)
*(Every change of people, append-only: a trigger refuses `UPDATE` and `DELETE`, as for `meters_reading_logs`. Ids and codes only, so closing an account still erases the person's data.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL, INDEX` | |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NULLABLE, INDEX` | `NULL` only for `ROLE_CHANGED` |
| `membership_id` | `UUID` | `FK(property_memberships.id), NULLABLE, INDEX` | `NULL` only for `ROLE_CHANGED` |
| `subject_user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | Whose membership or role changed |
| `relation_type` | `VARCHAR(32)` | `NULLABLE` | The relation after the change (`OWNER`, `TENANT`, `RESIDENT`) |
| `building_role` | `VARCHAR(32)` | `NULLABLE` | The new role, for `ROLE_CHANGED` only |
| `action` | `VARCHAR(24)` | `NOT NULL, CHECK` | `OPENED`, `REOPENED`, `RAISED`, `ENDED`, `END_PROPOSED`, `END_CONFIRMED`, `END_REJECTED`, `END_CANCELLED`, `ACCOUNT_CLOSED`, `RESTORED`, `CORRECTED`, `ROLE_CHANGED` |
| `actor_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | Who acted; `NULL` for the system (the clean-up) |
| `actor_is_party` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | The actor had an active membership in that object (the sole chairman's proposal) |
| `reason_code` | `VARCHAR(24)` | `NULLABLE, CHECK` | `SALE`, `DEATH`, `REPRESENTATIVE_CHANGE`, `WRONG_PERSON`, `OTHER`; for ends, proposals and corrections |
| `end_request_id` | `UUID` | `FK(property_membership_end_requests.id), NULLABLE` | The request a row belongs to |
| `corrects_log_id` | `UUID` | `FK(property_membership_log.id), NULLABLE` | For `RESTORED` (the end row) and `CORRECTED` (the corrected row) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL, INDEX` | When it was recorded (access always follows this, never a back-dated date) |

One row per membership and transition, written in the transaction of the change. Replaying a
membership's rows gives its current relation, `started_at`, `ended_at` and the current reason of
each end (a test). Who had owner access to an object on a date is read from here;
`property_memberships` keeps only the current state.

### Table: `property_membership_end_requests` (epic E16)
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL, INDEX` | |
| `membership_id` | `UUID` | `FK(property_memberships.id), NOT NULL, INDEX` | |
| `membership_started_at` | `TIMESTAMPTZ` | `NOT NULL` | The membership's `started_at` at the proposal; a confirmation requires it unchanged, so a request never ends a later period |
| `relation_type_at_proposal` | `VARCHAR(32)` | `NOT NULL` | `OWNER` |
| `reason_code` | `VARCHAR(24)` | `NOT NULL, CHECK` | As in the log |
| `proposed_by` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `proposed_by_is_party` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | |
| `proposed_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `status` | `VARCHAR(16)` | `NOT NULL, CHECK` | `PENDING`, `CONFIRMED`, `REJECTED`, `CANCELLED`, `SUPERSEDED`, `RESTORED` |
| `decided_by` | `UUID` | `FK(core_users.id), NULLABLE` | |
| `decided_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `UNIQUE` | `(membership_id) WHERE status = 'PENDING'` | | One pending request per membership |

Every other end of the membership (one's own end, an account close, an undo) marks its pending
request `SUPERSEDED`.

### Table: `property_log_corrections` (epic E16)
*(A correction of an end's reason after the subject's account was erased waits for a second board member.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `log_id` | `UUID` | `FK(property_membership_log.id), NOT NULL` | The corrected row |
| `reason_code` | `VARCHAR(24)` | `NOT NULL, CHECK` | The new reason |
| `proposed_by` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `proposed_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `status` | `VARCHAR(16)` | `NOT NULL, CHECK` | `PENDING`, `CONFIRMED`, `REJECTED` |
| `decided_by` | `UUID` | `FK(core_users.id), NULLABLE` | |
| `decided_at` | `TIMESTAMPTZ` | `NULLABLE` | |

A confirmed correction writes the `CORRECTED` row; a correction while the account exists writes
it at once without a row here.

---

### Table: `property_building_registry` (epic E12, tasks X1 and X2; migration 027)
The building passport from a public register: the proposal the chairman fetched and the block
the chairman accepted (docs/API.md section 1, "Building register facts"). One row per building.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `building_id` | `UUID` | `PK, FK(property_buildings.id) ON DELETE CASCADE` | |
| `proposal` | `JSONB` | `NULLABLE` | The country block as fetched, not yet accepted |
| `proposal_fetched_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `proposal_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who fetched it (never returned) |
| `accepted` | `JSONB` | `NULLABLE` | The block residents see as `registry_facts` |
| `accepted_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `accepted_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who accepted it (never returned) |
| `certificate_reminded_for` | `DATE` | `NULLABLE` | The `valid_until` of the energy certificate the last reminder was about (migration 029) |
| `certificate_reminded_threshold` | `INTEGER` | `NULLABLE, CHECK IN (180, 30, 0)` | The last threshold sent for that certificate; a new `valid_until` starts again |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- The blocks hold register data about the building only (the plugin DTOs have no field for a
  person). Each is stored as its country DTO serialised to JSON (decimals as strings) and
  validated again when read; a block that no longer fits its model (an incompatible `schema`)
  is treated as `null` and logged without its content.
- A row without `proposal` and `accepted` is deleted.

### Table: `property_registry_calls` (epic E12, S-10; migration 028)
The daily quota of register calls of the installation (docs/API.md section 1).

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `day` | `DATE` | `PK` | The UTC day |
| `calls` | `INTEGER` | `NOT NULL, CHECK >= 1` | Register calls made that day |

- Counted by one `INSERT ... ON CONFLICT DO UPDATE ... WHERE calls < limit`; rows older than 7
  days are deleted on the way.
- Migration 029 adds the two `certificate_*` columns above, `ENERGY_CERTIFICATE_EXPIRING` to the `event_type` checks of
  `notif_preferences` and `notif_deliveries`, and `building` to `subject_type` (section 5).

### Table: `property_service_contacts` (backend task 007; migration 045)
The contacts of the services residents call (docs/API.md section 1, "Service contacts"). Public:
anyone reads them without signing in.

| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id) ON DELETE CASCADE, NOT NULL` | |
| `kind` | `VARCHAR(32)` | `NOT NULL, CHECK IN (...)` | `EMERGENCY_DISPATCH`, `ELEVATOR`, `PLUMBER`, `ELECTRICIAN`, `HEATING`, `LOCKSMITH`, `MANAGEMENT`, `OTHER` |
| `name` | `VARCHAR(120)` | `NOT NULL` | The service, as the chairman typed it |
| `phone` | `VARCHAR(32)` | `NULLABLE` | E.164, or a short service number of 3-6 digits |
| `details` | `VARCHAR(500)` | `NULLABLE` | Free text: hours, e-mail, website |
| `position` | `INTEGER` | `NOT NULL, CHECK 0..999` | Order within the list |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Ties of `position` go by it |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `updated_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who added or last changed it (never returned) |

- `CHECK (phone IS NOT NULL OR details IS NOT NULL)` and `CHECK (kind <> 'EMERGENCY_DISPATCH' OR
  phone IS NOT NULL)`: the rules of `422 CONTACT_INCOMPLETE`.
- Index `(building_id, position)`. At most 50 rows per building, counted by the service under a
  transaction lock of the building.

## 3. Module: `meters` (Devices, Periods, Readings & Audit History)

### Table: `meters_devices`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Meter ID |
| `building_id` | `UUID` | `FK(property_buildings.id), INDEX` | Always populated |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NULLABLE, INDEX` | **`NULL` = Building Master Meter in basement**; `UUID` = Apartment meter |
| `resource_type` | `VARCHAR(32)` | `NOT NULL` | Enum: `COLD_WATER`, `HOT_WATER`, `ELECTRICITY`, `HEAT`, `GAS` |
| `serial_number` | `VARCHAR(100)` | `NULLABLE` | Physical meter serial number; `NULL` until set (optional since epic E13 R3: few people know it at the start; the chairman sets it later, R8) |
| `location_label` | `VARCHAR(100)` | `NOT NULL, DEFAULT 'Main'` | e.g., `'Kitchen'`, `'Bathroom'`, `'Basement Master'` |
| `unit` | `VARCHAR(16)` | `NOT NULL, DEFAULT 'm3'` | `'m3'`, `'kWh'`, `'MWh'` |
| `initial_value` | `NUMERIC(12, 3)`| `NULLABLE` | Starting reading upon installation/replacement; `NULL` = no known start (a meter imported without it, epic E13 R3b): its first reading starts it |
| `max_monthly_delta` | `NUMERIC(12, 3)`| `NOT NULL, DEFAULT 25.000` | Threshold triggering the 2-step anomaly confirmation |
| `is_active` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Set to `FALSE` when meter is replaced |

### Table: `meters_periods`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Period ID |
| `building_id` | `UUID` | `FK(property_buildings.id)` | Building ID |
| `period_code` | `VARCHAR(7)` | `NOT NULL, INDEX` | Format `'YYYY-MM'` (e.g., `'2026-10'`) |
| `status` | `VARCHAR(32)` | `NOT NULL` | Enum: `OPEN_FOR_RESIDENTS`, `REVIEW_BY_BOARD`, `LOCKED` |
| `due_date` | `TIMESTAMPTZ` | `NOT NULL` | End of the local deadline day in `INSTANCE_TIMEZONE` (default `Europe/Tallinn`), stored in UTC: `2026-11-04 23:59:59` Tallinn = `2026-11-04 21:59:59 UTC`. Reading reminders are computed from it. Migration 006 moved deadlines written by the old rule (23:59:59 UTC) to local midnight of the same date |
| `UNIQUE` | `(building_id, period_code)` | | One accounting period per month per building. The period opener (docs/ARCHITECTURE.md 9) inserts the current month on the 1st with `ON CONFLICT DO NOTHING` on this key |

### Table: `meters_readings`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Reading ID |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | Building of both the meter and the period (enforced, see below) |
| `meter_id` | `UUID` | `FK(meters_devices.id), INDEX` | Target meter |
| `period_id` | `UUID` | `FK(meters_periods.id), INDEX` | Accounting period |
| `value` | `NUMERIC(12, 3)`| `NOT NULL` | Current cumulative meter reading |
| `previous_value` | `NUMERIC(12, 3)`| `NOT NULL` | Snapshot of prior period's value (or `initial_value`, or the value given with the first reading of a meter without a start, or `value` itself for a start; see `previous_origin`) |
| `consumption_delta` | `NUMERIC(12, 3)`| `NOT NULL` | `value - previous_value` |
| `source` | `VARCHAR(32)` | `NOT NULL` | Enum: `RESIDENT`, `ADMIN_OVERRIDE`, `AUTO_ESTIMATED`, `IOT_WEBHOOK` |
| `previous_origin` | `VARCHAR(16)` | `NOT NULL, DEFAULT 'HISTORY'` | Where `previous_value` came from (epic E13 R3b): `HISTORY` (an earlier period's reading), `INITIAL` (the meter's `initial_value`), `SUBMITTED` (given with the first reading of a meter without a start), `START` (the reading started the meter: `previous_value = value`). The migration sets `INITIAL` on each meter's earliest reading and `HISTORY` on the others |
| `is_anomaly_confirmed`| `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | `TRUE` if user passed 2-step popup confirmation |
| `submitted_by_user_id`| `UUID` | `FK(core_users.id), NULLABLE`| User who submitted/modified (NULL if system `AUTO_ESTIMATED`) |
| `recorded_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamp of last modification (ORM `onupdate`; a raw `INSERT … ON CONFLICT DO UPDATE` must set it explicitly) |
| `UNIQUE` | `(meter_id, period_id)` | | **Strictly 1 active reading per meter per period** |

**Integrity constraints of `meters_*` tables** (enforced by PostgreSQL, so no code path can bypass them):
- Every enum column (`resource_type`, `unit`, `status`, `source`) has a named `CHECK (… IN (…))`.
- `meters_periods.period_code` must match `^[0-9]{4}-(0[1-9]|1[0-2])$`.
- `meters_devices`: `initial_value >= 0` (when set) and `max_monthly_delta > 0`.
- `meters_readings`: `previous_origin = 'START'` only with `previous_value = value`.
- `meters_readings`: `value >= 0`, `previous_value >= 0`, and `consumption_delta = value - previous_value` (the stored delta can never disagree with the values).
- `meters_reading_logs` is append-only: triggers reject every `UPDATE`, `DELETE` and `TRUNCATE`.
- **One building per row chain.** `meters_devices` and `meters_periods` are `UNIQUE (id, building_id)`, and `property_apartments` is `UNIQUE (id, building_id)`. Composite foreign keys then guarantee that:
  - a reading's meter and period belong to the reading's building: `(meter_id, building_id)` → `meters_devices` and `(period_id, building_id)` → `meters_periods`;
  - an apartment meter's apartment is in the meter's building: `(apartment_id, building_id)` → `property_apartments`. Master meters with `apartment_id NULL` are not checked.
- `CHECK` constraints and triggers are invisible to `alembic check`. `tests/core/test_migrations.py` therefore compares every constraint and index of a migrated database with one built from the models, and asserts that the triggers exist.
- **Known gap (additive migration later):** there is no link from a replaced meter to its successor, and no `installed_at` / `deactivated_at`. Only `is_active` exists.

### Table: `meters_reading_logs` (Immutable Audit Trail)
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Log entry ID |
| `reading_id` | `UUID` | `FK(meters_readings.id), INDEX`| Parent reading record |
| `old_value` | `NUMERIC(12, 3)`| `NULLABLE` | `NULL` on initial insert; previous value on update |
| `new_value` | `NUMERIC(12, 3)`| `NOT NULL` | New value saved |
| `source` | `VARCHAR(32)` | `NOT NULL` | Source of this specific change |
| `changed_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE`| Actor ID |
| `reason` | `VARCHAR(500)` | `NULLABLE` | e.g., `"Resident update"`, `"Chairman correction"`, `"3-month avg estimate"` |
| `changed_at` | `TIMESTAMPTZ` | `NOT NULL` | When the change occurred |

---

## 4. Module: `communication` (Emergency Alerts, Notices & Micro-Forum)

### Table: `comm_posts`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Post ID |
| `building_id` | `UUID` | `FK(property_buildings.id), INDEX` | Building ID |
| `author_user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | Internal author ID (masked before API output, never returned) |
| `author_apartment_id`| `UUID` | `NULLABLE` | Context apartment for privacy badge resolution (`NULL` = no apartment context, e.g. a board post) |
| `post_type` | `VARCHAR(32)` | `NOT NULL, INDEX` | Enum: `EMERGENCY`, `OFFICIAL_NOTICE`, `FORUM_TOPIC`, `APARTMENT_THREAD` (a conversation between the board and one apartment, epic E8), `BOARD_TOPIC` (the board's micro-forum, epic E8, migration 014) |
| `category` | `VARCHAR(50)` | `NOT NULL, DEFAULT 'GENERAL'` | Enum: `GENERAL`, `WATER_SHUTOFF`, `MAINTENANCE`, `MARKETPLACE` |
| `title` | `VARCHAR(255)` | `NOT NULL` | Headline |
| `body` | `TEXT` | `NOT NULL` | Content (the API caps it at 10000 characters) |
| `target_scope` | `VARCHAR(32)` | `NOT NULL, DEFAULT 'ALL_BUILDING'`| Enum: `ALL_BUILDING` (the apartments), `ENTRANCE`, `APARTMENT_LIST`, `ALL_OBJECTS` (every object), `KINDS` (epic E14, migration 038) |
| `target_entrance` | `INTEGER` | `NULLABLE` | Populated if `target_scope == 'ENTRANCE'` |
| `target_apartment_ids`| `JSONB` | `NULLABLE` | Non-empty array of apartment UUID strings if `target_scope == 'APARTMENT_LIST'` (SQL `NULL` otherwise, never JSON `null`) |
| `target_kinds` | `JSONB` | `NULLABLE` | Non-empty array of kinds (`APARTMENT`, `PARKING`, `GARAGE`) if `target_scope == 'KINDS'` (SQL `NULL` otherwise; migration 038) |
| `is_active` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | For `EMERGENCY`: `TRUE` while the banner is active, `FALSE` once resolved. Always `TRUE` for other types |
| `comments_enabled` | `BOOLEAN` | `NOT NULL, DEFAULT TRUE` | Board can disable comments on official notices. Always `TRUE` for `APARTMENT_THREAD` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL, INDEX` | Creation timestamp |
| `last_activity_at` | `TIMESTAMPTZ` | `NOT NULL` | `created_at` of the post, moved to the `created_at` of each new comment with `greatest()` (concurrent comments never move it back). Migration 012 fills existing rows from their newest comment. The thread inbox sorts by it |
| `deleted_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when a forum topic or a board topic was deleted by the chairman or a board member (soft delete: hidden from every read) |
| `deleted_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | Who deleted it |
| `edited_at` | `TIMESTAMPTZ` | `NULLABLE` | When the author last changed the title or body (migration 025); only forum and board topics are edited |
| `hidden_at` | `TIMESTAMPTZ` | `NULLABLE` | Set while the board hides a forum topic (migration 025); only `FORUM_TOPIC` rows can be hidden (check) |
| `hidden_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | Who hid it (never returned) |
| `hidden_reason` | `VARCHAR(500)` | `NULLABLE` | The board's reason; shown only to the author and the board. The three hidden columns are set and cleared together (check) |

### Table: `comm_comments`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Comment ID |
| `post_id` | `UUID` | `NOT NULL, INDEX` | Parent post (composite FK with `building_id`, see below) |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | The post's building; ties the comment and its author apartment to it |
| `author_user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | Internal user ID (never returned) |
| `author_apartment_id`| `UUID` | `NULLABLE` | Context apartment |
| `body` | `TEXT` | `NOT NULL` | Comment text (the API caps it at 4000 characters) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamp |
| `edited_at` | `TIMESTAMPTZ` | `NULLABLE` | When the author last changed the body (migration 025) |
| `hidden_at` | `TIMESTAMPTZ` | `NULLABLE` | Set while the board hides the comment (migration 025); the comment stays as a placeholder |
| `hidden_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | Who hid it (never returned) |
| `hidden_reason` | `VARCHAR(500)` | `NULLABLE` | The board's reason; the three hidden columns are set and cleared together (check) |

### Table: `comm_emergency_acks`
*(Who pressed "Acknowledge" on an emergency banner; the banner stays hidden for that user)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Acknowledgement ID |
| `post_id` | `UUID` | `FK(comm_posts.id), NOT NULL` | The emergency post |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | The user who acknowledged |
| `acknowledged_at` | `TIMESTAMPTZ` | `NOT NULL` | First acknowledgement (repeats keep it) |
| `UNIQUE` | `(post_id, user_id)` | | One acknowledgement per user and post |

**Integrity constraints of `comm_*` tables** (enforced by PostgreSQL, covered by `tests/core/test_migrations.py`):
- Every enum column (`post_type`, `category`, `target_scope`) has a named `CHECK (… IN (…))`.
- `ck_comm_posts_target_consistent`: `ALL_BUILDING` and `ALL_OBJECTS` have neither entrance nor apartment list nor kinds; `ENTRANCE` has an entrance only; `APARTMENT_LIST` has a non-empty JSON array of canonical lowercase UUID strings (checked with `jsonb_path_exists`) and no entrance or kinds; `KINDS` has a non-empty JSON array of known kinds (one unknown string would break every read of the row) and nothing else. The list is tested with an explicit `IS NOT NULL`, because a CHECK whose result is `NULL` counts as passed. `target_entrance > 0`. Covered by `tests/communication/test_models.py`.
- `ck_comm_posts_forum_whole_building`: a `FORUM_TOPIC` is `ALL_BUILDING`, `ALL_OBJECTS` or `KINDS` (migration 038; the service keeps forum topics `ALL_BUILDING` until epic E14 K3); `ck_comm_posts_board_topic_whole_building`: so is a `BOARD_TOPIC` (its audience is the board, decided by the post type), and it has no author apartment. That its comments have no author apartment either is checked by the service only.
- `ck_comm_posts_thread_one_apartment`: an `APARTMENT_THREAD` is `APARTMENT_LIST` with exactly one apartment (`NOT jsonb_path_exists(target_apartment_ids, '$[1]')`; the target check above already makes the list a non-empty array). `ck_comm_posts_thread_comments_enabled`: an `APARTMENT_THREAD` always takes comments.
- `ck_comm_posts_activity_after_creation`: `last_activity_at >= created_at`.
- Index `ix_comm_posts_building_type_activity (building_id, post_type, last_activity_at)` for the thread inbox.
- Indexes `ix_comm_posts_author_created` and `ix_comm_comments_author_created`, `(author_user_id, created_at)`, for the per-author limits (migration 048, backend task 018).
- `ck_comm_posts_only_emergency_inactive`: only an `EMERGENCY` can have `is_active = FALSE`.
- Titles and bodies are never blank (`btrim(...) <> ''`).
- `ck_comm_posts_only_topics_deleted` (was `ck_comm_posts_only_forum_deleted` before migration 014): only a `FORUM_TOPIC` or a `BOARD_TOPIC` can be deleted (threads are a record); `ck_comm_posts_deleted_consistent`: `deleted_at` and `deleted_by_user_id` are set together.
- **One building per row chain.** `comm_posts` is `UNIQUE (id, building_id)`. Composite foreign keys guarantee that a comment is in its post's building, `(post_id, building_id)` → `comm_posts`, and that the author's context apartment of a post or comment is in that building, `(author_apartment_id, building_id)` → `property_apartments`. A `NULL` apartment is not checked.
- Not enforced by the database: that a targeted apartment id exists (JSONB has no foreign keys) and that the author belongs to the building. The service checks both on insert.

---

## 5. Module: `notifications` (epic E1)

*Design: [docs/epics/E1_NOTIFICATIONS.md](epics/E1_NOTIFICATIONS.md). `notif_channel_bindings`, `notif_preferences` and `notif_deliveries` exist since task N2 (migration 006); `notif_link_codes` and `notif_link_attempts` since Telegram (N4, migration 007).*

Shared enums (each has a named `CHECK (… IN (…))`):
- `channel`: `in_app`, `email`, `telegram`, `webpush`; *(planned, N7)* `mobile_push` (push to the
  native phone app through FCM). N7 adds it in a migration to every `channel` check below, including
  the binding checks, so wherever `('telegram', 'webpush')` appears it becomes
  `('telegram', 'webpush', 'mobile_push')`.
- `event_type`: `EMERGENCY_PUBLISHED`, `EMERGENCY_RESOLVED`, `READING_DEADLINE`, `PERIOD_REVIEW`,
  `APARTMENT_MESSAGE`, `APARTMENT_MESSAGE_TO_BOARD` (epic E8, migration 013), `POLL_OPENED`
  (epic E3, migration 016), the later ones of docs/API.md section 6, `JOIN_REQUEST_SUBMITTED`
  (epic E13 R4c, migration 034) and `BOARD_ROLE_CHANGED` (task 017, migration 047)
- delivery `status`: `PENDING`, `SENDING`, `SENT`, `FAILED`, `SKIPPED`

### Table: `notif_channel_bindings`
*(Where a user can be reached on an external channel: one Telegram chat, or one WebPush device. E-mail needs no binding: a user is reachable when `core_users.email` is set; `in_app` is always available.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Binding ID |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | Owner of the binding |
| `channel` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('telegram', 'webpush')` | |
| `config` | `JSONB` | `NULLABLE` | Telegram: `{"chat_id": 123}`; WebPush: `{"endpoint", "p256dh", "auth"}`; mobile push *(N7)*: `{"token", "platform"}` (`android` or `ios`). Wiped (`NULL`) on revoke. Never returned by the API, never logged |
| `address_hash` | `VARCHAR(64)` | `NOT NULL` | Hex HMAC-SHA-256 (key `NOTIFICATIONS_HASH_SECRET`) of the chat id, the endpoint URL or the FCM token. Keyed, because a plain hash of a 10-digit chat id is reversible |
| `label` | `VARCHAR(100)` | `NULLABLE` | Device label chosen by the client, e.g. `"Chrome on Android"` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `revoked_at` | `TIMESTAMPTZ` | `NULLABLE` | Set on unlink, on logout (the client deletes its device binding), on a Telegram 403, on a push service 404/410 or an endpoint that fails the check at send time, when another user subscribes the same endpoint, or *(N7)* on FCM `UNREGISTERED` / `SENDER_ID_MISMATCH` and a token refresh (`replaces_binding_id`) |
| `UNIQUE` | `(channel, address_hash) WHERE revoked_at IS NULL` | | Partial unique index `uq_notif_channel_bindings_active_address`: an active chat or endpoint belongs to one user. Moving it to another user revokes the old binding first |
| `UNIQUE` | `(user_id) WHERE channel = 'telegram' AND revoked_at IS NULL` | | Partial unique index `uq_notif_channel_bindings_one_telegram`: one active Telegram chat per user |

- `ck_notif_channel_bindings_config_revoked`: `(revoked_at IS NULL) = (config IS NOT NULL)`.
- **Retention:** a binding revoked more than `NOTIFICATIONS_RETENTION_DAYS` ago that no delivery refers to is deleted by the scheduler.
- At most 10 active WebPush bindings per user (checked by the service under advisory locks on the user, then the endpoint); *(N7)* likewise at most 10 active mobile push bindings.

### Table: `notif_preferences`
*(Only deviations from the defaults are stored; no row means the default of docs/API.md section 6.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `event_type` | `VARCHAR(32)` | `NOT NULL` | Enum `event_type` |
| `channel` | `VARCHAR(16)` | `NOT NULL` | Enum `channel` |
| `enabled` | `BOOLEAN` | `NOT NULL` | |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `UNIQUE` | `(user_id, event_type, channel)` | | |

### Table: `notif_link_codes`
*(One-time codes that link a Telegram chat to a user.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | |
| `code_hash` | `VARCHAR(64)` | `NOT NULL, UNIQUE` | Hex HMAC-SHA-256 of the upper-cased code (Crockford base32, 8 characters); the code itself is shown once and never stored |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Used for the limit of 5 codes per user per hour |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | `created_at + 10 minutes` |
| `used_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when a chat redeemed the code; a used or expired code is rejected |

### Table: `notif_link_attempts`
*(Rate limit for `/start <code>` messages: at most 10 per chat per hour, counted across processes.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `address_hash` | `VARCHAR(64)` | `NOT NULL` | Same keyed hash of the Telegram chat id as in `notif_channel_bindings` |
| `attempted_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `succeeded` | `BOOLEAN` | `NOT NULL` | |
| `INDEX` | `(address_hash, attempted_at)` | | |

Rows of `notif_link_codes` and `notif_link_attempts` older than 24 hours are deleted by the scheduler.

### Table: `notif_deliveries`
*(One message to one user on one channel; for `telegram` / `webpush` also one binding. Holds no message text and no contact data: titles and links are rendered from the subject.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Delivery ID (also the in-app notification id) |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL` | Recipient |
| `channel` | `VARCHAR(16)` | `NOT NULL` | Enum `channel` |
| `binding_id` | `UUID` | `FK(notif_channel_bindings.id), NULLABLE` | Set exactly for `telegram` and `webpush` |
| `event_type` | `VARCHAR(32)` | `NOT NULL` | Enum `event_type` |
| `dedup_key` | `VARCHAR(128)` | `NOT NULL` | `emergency:{post_id}`, `emergency_resolved:{post_id}`, `reading_deadline:{period_id}`, `period_review:{period_id}:{event_id}` (the event id of that status change, so a reopened period can be reviewed again), `apartment_message:{post_id}` for a new thread and `apartment_message:{post_id}:{comment_id}` for a reply, `poll_opened:{poll_id}`, `issue_reported:{issue_id}`, `issue_status:{change_id}` (the timeline entry of a status change or a merge), `maintenance_due:{occurrence_id}:{due_date}:{reminder_number}` (a moved occurrence is published again under its new date), `notice_published:{post_id}`, `storage_alert:{event_id}`, `energy_certificate:{building_id}:{valid_until}:{threshold}` |
| `subject_type` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('post', 'period', 'poll', 'issue', 'maintenance_task', 'storage', 'building', 'join_request')` | What the notification is about (`poll` since migration 016, `issue` since 019, `maintenance_task` since 021, `storage` since 024, `building` since 029, `join_request` since 034) |
| `subject_id` | `UUID` | `NOT NULL` | `comm_posts.id`, `meters_periods.id`, `gov_polls.id`, `iss_issues.id`, `maint_tasks.id`, or `property_buildings.id` for `storage` and `building` (no FK: other modules' tables) |
| `params` | `JSONB` | `NOT NULL, DEFAULT '{}'` | PII-free render parameters: `category`, `target_scope`, `target_entrance`, `period_code`, `due_date`; for thread messages `apartment_id`, `apartment_number`, `from_board`; for a poll `closes_at`; for an issue `category`, `entrance`, and for a status notice `status`, `merged`; for a maintenance reminder `occurrence_id`, `due_date`, `overdue`, `reminder_number`; for a storage alert `threshold`, `used_percent`; for an energy certificate `valid_until`, `days_left`, `threshold` |
| `locale` | `VARCHAR(5)` | `NOT NULL, CHECK IN ('et', 'ru', 'en')` | Language for the external text, resolved at insert time (`core_users.locale` or `DEFAULT_LOCALE`) |
| `priority` | `SMALLINT` | `NOT NULL` | `0` for `EMERGENCY_PUBLISHED` only, `1` for everything else; lower is sent first |
| `status` | `VARCHAR(16)` | `NOT NULL` | Enum delivery `status` |
| `attempts` | `INTEGER` | `NOT NULL, DEFAULT 0` | Send attempts so far (at most 5); the claim increments it |
| `next_attempt_at` | `TIMESTAMPTZ` | `NOT NULL` | When a `PENDING` row is due |
| `lease_until` | `TIMESTAMPTZ` | `NULLABLE` | Set while `SENDING`; an expired lease is claimed again |
| `last_attempt_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `error_code` | `VARCHAR(64)` | `NULLABLE` | Machine code of the last failure or skip reason. Skips: `DEMO_MODE`, `CHANNEL_NOT_ENABLED`, `USER_INACTIVE`, `NO_EMAIL`, `PREFERENCE_OFF`, `POST_RESOLVED`, `EMERGENCY_TOO_OLD`, `DEADLINE_PASSED` (a reading reminder after `due_date`), `SUBJECT_NOT_FOUND`, `POLL_NOT_OPEN` (a poll closed or cancelled before sending), `ISSUE_ENDED` (an issue report that ended before sending), `URGENT_CLEARED` (an urgent issue alert whose flag the board cleared before sending), `TASK_DONE` / `TASK_NOT_ACTIVE` / `TASK_MOVED` (a maintenance reminder whose occurrence was closed, whose task was paused, or whose date was moved before sending), `STATUS_OUTDATED` (an issue status notice whose status changed again), `BINDING_REVOKED`. Failures: `SMTP_REJECTED`, `SMTP_AUTH_FAILED`, `SMTP_NOT_SUPPORTED`, `EMAIL_INVALID`, `TELEGRAM_BLOCKED`, `TELEGRAM_CHAT_NOT_FOUND`, `WEBPUSH_GONE` (404/410), `WEBPUSH_ENDPOINT_REJECTED`, `WEBPUSH_INVALID_KEYS` (these five also revoke the binding), `TELEGRAM_BAD_REQUEST`, `TELEGRAM_AUTH_FAILED`, `WEBPUSH_AUTH_FAILED`, `WEBPUSH_PAYLOAD_TOO_LARGE`, `WEBPUSH_REJECTED`, `LEASE_EXPIRED`, or the last retryable code (`SMTP_TEMPORARY`, `SMTP_UNAVAILABLE`, `TELEGRAM_RATE_LIMITED`, `TELEGRAM_UNAVAILABLE`, `WEBPUSH_RATE_LIMITED`, `WEBPUSH_UNAVAILABLE`, `CHANNEL_TIMEOUT`, `CHANNEL_ERROR`, `PREPARE_ERROR`) after 5 attempts. Never provider text |
| `trace_id` | `VARCHAR(32)` | `NULLABLE` | Trace of the request that caused the event |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `sent_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `read_at` | `TIMESTAMPTZ` | `NULLABLE` | In-app only: when the user read it |

**Integrity constraints and indexes of `notif_deliveries`:**
- Constraint names use the full table name, like the rest of the schema.
- `uq_notif_deliveries_dedup`: `UNIQUE NULLS NOT DISTINCT (dedup_key, user_id, channel, binding_id)`, a named constraint so inserts can use `ON CONFLICT ON CONSTRAINT … DO NOTHING`.
- `ck_notif_deliveries_binding_channel`: `binding_id IS NOT NULL` exactly when `channel IN ('telegram', 'webpush')`.
- `ck_notif_deliveries_lease`: `lease_until IS NOT NULL` exactly when `status = 'SENDING'`.
- `ck_notif_deliveries_read_in_app`: `read_at` only for `channel = 'in_app'`.
- `ck_notif_deliveries_attempts`: `attempts BETWEEN 0 AND 5`; `ck_notif_deliveries_priority`: `priority IN (0, 1)`.
- `ix_notif_deliveries_due`: partial index `(priority, next_attempt_at) WHERE status IN ('PENDING', 'SENDING')` for the dispatcher.
- `ix_notif_deliveries_feed`: `(user_id, created_at DESC) WHERE channel = 'in_app'` for the feed.
- `ix_notif_deliveries_external_recent`: `(user_id, created_at) WHERE channel <> 'in_app'`, for `THREAD_NOTICE_COOLDOWN` (docs/API.md section 6; migration 048).
- **Claiming never breaks the `attempts` check.** The claim takes `PENDING` rows that are due and `SENDING` rows whose lease expired, both only with `attempts < 5`. In the same transaction, an expired `SENDING` row with `attempts = 5` becomes `FAILED` with `error_code = 'LEASE_EXPIRED'`.
- `in_app` rows are inserted as `SENT` with `attempts = 0` and `next_attempt_at = sent_at = created_at`, and never go through the dispatcher.
- **Retention:** rows older than `NOTIFICATIONS_RETENTION_DAYS` (default 180) are deleted by the scheduler.

---

## 6. Core infrastructure (`src/core`): durable domain events, the installation marker, the write probe, the usage counters and the operating mode

*`src/core/` holds no domain models, but it owns these infrastructure tables: the persistent part of the event outbox (docs/BACKEND_CONVENTIONS.md 2.B) and the installation marker (epic E13, task R1). Their models live in `src/core/` and are listed in `src/app/models_registry.py`.*

### Table: `core_domain_events`
*(Every domain event, written in the same transaction as the change that caused it. Payloads carry ids, codes and values only, never names, e-mails, phones, titles or bodies.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | The event's `event_id` |
| `event_type` | `VARCHAR(64)` | `NOT NULL` | Class name, e.g. `EmergencyAlertPublished`; resolved through the event type registry |
| `building_id` | `UUID` | `NULLABLE` | Building of the event when it has one (no FK: kept for statistics even after building data changes). N1b adds `building_id` to `MeterReadingSubmitted`, so every current event has one |
| `payload` | `JSONB` | `NOT NULL` | The event's fields; UUIDs, `Decimal` values and timestamps as strings, enums as their values |
| `traceparent` | `VARCHAR(64)` | `NULLABLE` | W3C trace context of the request that caused the event; the relay continues that trace, so deliveries keep the request's `trace_id` |
| `occurred_at` | `TIMESTAMPTZ` | `NOT NULL` | The event's `occurred_at` |
| `published_at` | `TIMESTAMPTZ` | `NULLABLE` | Set once every handler succeeded; `NULL` = still to publish |
| `publish_attempts` | `INTEGER` | `NOT NULL, DEFAULT 0` | Failed or claimed attempts so far (at most 10) |
| `next_attempt_at` | `TIMESTAMPTZ` | `NOT NULL` | When the relay may take the row (`occurred_at` at first); moved forward on every claim, which also keeps other workers away |
| `failed_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when the 10th attempt fails; the row is skipped from then on (poison row: logged and counted in `domain_events.failed`) |
| `last_error` | `VARCHAR(64)` | `NULLABLE` | Machine code, e.g. `UNKNOWN_EVENT_TYPE`, `PAYLOAD_INVALID`, `HANDLER_FAILED`; never exception text |

- `ix_core_domain_events_unpublished`: partial index `(next_attempt_at) WHERE published_at IS NULL AND failed_at IS NULL`, for the relay.
- `ix_core_domain_events_building_time`: `(building_id, occurred_at)`, for statistics.
- **Retention:** the relay deletes published rows older than `DOMAIN_EVENTS_RETENTION_DAYS` (default 365; `0` keeps them forever). Unpublished and failed rows are kept for investigation.
- Seeding (`src/app/seed.py`) writes no events.

### Table: `core_instance` (epic E13, task R1; migration 030)
*(Which installation the database belongs to (docs/BACKLOG.md B-4). At most one row, written by the startup check `python -m src.core.instance` (docs/ARCHITECTURE.md section 14) when it first meets the database, never changed by the application afterwards. Holds no personal data.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `SMALLINT` | `PK, CHECK (id = 1)` | Always 1, so the table holds one row at most |
| `instance_id` | `VARCHAR(64)` | `NOT NULL` | The `INSTANCE_ID` of the installation that first started on this database |
| `demo` | `BOOLEAN` | `NOT NULL` | `true` when the database was first started in demo mode or with the demo seed (`DEMO_MODE_ENABLED` or `SEED_DEMO_DATA`): its people are fictitious. Demo mode is refused on a database with `false`, and outside `ENVIRONMENT` local, dev and test running without demo mode on a database with `true` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL, DEFAULT now()` | When the marker was written |

- The files directory carries the same id in the file `FILES_DIR/INSTANCE` (docs/DEPLOYMENT.md "Demo mode and the installation marker").
- A database that existed before migration 030 gets its marker on its first start after it, with the settings of that start (dev and prod: demo).

### Table: `core_health_probe` (epic E17, task H4; migration 043)
*(The write probe of `/health/detail` (docs/API.md section 16): the loop `health-probe` writes (inserts or updates) its one row every minute and commits, which proves the database accepts writes. Holds no personal data.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `SMALLINT` | `PK, CHECK (id = 1)` | Always 1; the migration inserts the row, and the probe puts it back if it is missing |
| `checked_at` | `TIMESTAMPTZ` | `NOT NULL` | The time of the last successful write probe |

### Table: `core_usage_months` (task stats/1; migration 044)
*(Counters per UTC month of what the installation keeps no rows of, for the statistics `stats/1` (docs/API.md section 17): e-mails, which leave no row of their own on every path, and chat messages, which live 2 hours. Counts only: no address, no text, no user.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `counter` | `VARCHAR(32)` | `PK, CHECK IN ('EMAIL_SENT', 'EMAIL_FAILED', 'CHAT_MESSAGES')` | What is counted; a new counter changes the check in its own migration |
| `month` | `DATE` | `PK, CHECK (day 1)` | The first day of the UTC month |
| `value` | `BIGINT` | `NOT NULL, CHECK >= 0` | The count so far |

- `EMAIL_SENT` and `EMAIL_FAILED` are added by the e-mail channel itself after each attempt
  (`PluginRegistry.count_email`), so every path counts: notifications, sign-in links,
  invitations, test e-mails. The count is written by a task of its own in a short transaction,
  after the attempt and outside it: a failure or a slow database is logged and never fails or
  delays the e-mail.
- `CHAT_MESSAGES` is added in the transaction that stores the message.
- **Retention:** none; one row per counter and month.

### Table: `core_operating_mode` (backend task 003; migration 046)
*(Read-only and the maintenance notice of the installation (docs/API.md section 18), written only by the operator commands of `python -m src.core.operating` (docs/CONTRACT.md section 8); no row means writable and no notice. The app reads it at start-up and every 2 seconds. A backup leaves its data out (`pg_dump --exclude-table-data=core_operating_mode`), so a restored installation starts writable. Holds no personal data.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `SMALLINT` | `PK, CHECK (id = 1)` | Always 1, so the table holds one row at most |
| `read_only` | `BOOLEAN` | `NOT NULL` | Every write refused but signing in and out |
| `read_only_since` | `TIMESTAMPTZ` | `CHECK (NULL exactly when NOT read_only)` | When read-only was switched on |
| `maintenance_starts_at` | `TIMESTAMPTZ` | `CHECK (NULL together with maintenance_ends_at)` | Start of the planned work of the notice |
| `maintenance_ends_at` | `TIMESTAMPTZ` | | Its end; the notice is shown until then |
| `changed_at` | `TIMESTAMPTZ` | `NOT NULL` | The last change by a command |

---

## 7. Module: `auth` (epic E7)

*Design: [docs/epics/E7_LOGIN.md](epics/E7_LOGIN.md). API: docs/API.md section 7. `auth_sessions` and `auth_refresh_tokens` exist since A2 (migration 008, which also stores the existing `core_users.email` values in canonical form). `auth_tokens` and `auth_attempts` exist since A3 (migration 009). `auth_invitations` and the invitation column of `auth_tokens` exist since A4 (migration 010, which also adds `property_memberships.started_at` and `ended_at`). `core_user_identities` moved here with A5 (migration 011). The language and the send queue of invitations, and the attempt kinds `BULK_INVITATION` and `INVITATION_MAIL`, came with epic E13 task R4a (migration 032). The join codes, join requests and their decisions, and the attempt kind `JOIN`, came with task R4c (migration 034); `send_failures`, the limit of refusals, with migration 035. Migration 036 stored the phones of `core_users` and `auth_join_requests` in E.164 form.*

*All hashes are keyed HMAC-SHA-256 (hex, 64 characters) with `AUTH_HASH_SECRET`; a prefix such as `ip:` or `user:` is part of the hashed input, never stored. Rotating the secret ends every session and voids every open link and invitation.*

### Table: `core_user_identities` (moved here from `property`)
Columns as in section 1, plus:
- `created_at` `TIMESTAMPTZ NOT NULL`;
- `requires_link_sign_in` `BOOLEAN NOT NULL DEFAULT false`: set on a password after 100 failures
  in a day; cleared when the person signs in with an e-mail link or sets a new password. While
  set, the password login answers like any failure.
- Partial unique index `uq_core_user_identities_password_user`: `(user_id) WHERE provider =
  'password'`, one password per account even after `AUTH_HASH_SECRET` is rotated (setting a
  password updates the row, `subject_hash` included).

### Table: `auth_sessions`
*(One sign-in on one device; its refresh tokens rotate.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Session id, the `sid` claim of access tokens |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | |
| `auth_method` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('MAGIC_LINK', 'PASSWORD', 'REGISTRATION')` | How the person signed in |
| `authenticated_at` | `TIMESTAMPTZ` | `NOT NULL` | When the person proved control (the `auth_time` claim); a refresh does not change it |
| `last_used_at` | `TIMESTAMPTZ` | `NOT NULL` | Last refresh |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | 7 days after the last refresh, never after `max_expires_at` |
| `max_expires_at` | `TIMESTAMPTZ` | `NOT NULL` | `authenticated_at + 90 days` |
| `revoked_at` | `TIMESTAMPTZ` | `NULLABLE` | Logout, "sign out everywhere", a reused refresh token, a password change, an account closed |
| `device_kind` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('DESKTOP_BROWSER', 'MOBILE_BROWSER', 'UNKNOWN')` | Coarse, from the `User-Agent`; the raw header is never stored |

### Table: `auth_refresh_tokens`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `session_id` | `UUID` | `FK(auth_sessions.id) ON DELETE CASCADE, NOT NULL, INDEX` | |
| `token_hash` | `VARCHAR(64)` | `NOT NULL, UNIQUE` | Keyed hash of the 32-byte cookie value |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `rotated_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when replaced; a use more than 60 s later revokes the session |
| `replaced_by_id` | `UUID` | `FK(auth_refresh_tokens.id), NULLABLE` | The successor |

- Partial unique index `uq_auth_refresh_tokens_current`: `(session_id) WHERE rotated_at IS NULL`, so a session has one current token.
- A refresh locks the token row (`SELECT … FOR UPDATE`), so two refreshes of one token are serialized.

### Table: `auth_invitations`
*(The only way into the system and the only way to another apartment or a staff role: docs/API.md section 7, "Invitations".)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `kind` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('OWNER', 'TENANT', 'STAFF')` | |
| `email` | `VARCHAR(255)` | `NOT NULL, INDEX` | Canonical form |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NULLABLE` | Set exactly for `OWNER` and `TENANT` |
| `building_role` | `VARCHAR(32)` | `NULLABLE, CHECK IN ('BOARD', 'ACCOUNTANT', 'CHAIRMAN')` | Set exactly for `STAFF` |
| `invited_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | `NULL` for the operator command (first chairman) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `last_sent_at` | `TIMESTAMPTZ` | `NOT NULL` | When its newest e-mail went out (the queue sets it on success); for a new invitation whose first e-mail is still queued, the time it was created |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | `last_sent_at + 7 days`; a resend by the inviter or the chairman moves it, a resend through `POST …/magic-link` does not. Queuing an e-mail (R4a) sets it to that time + 7 days, so a queued invitation is pending; it is set again when the e-mail goes out |
| `accepted_at` | `TIMESTAMPTZ` | `NULLABLE` | |
| `accepted_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | Set with `accepted_at` |
| `membership_id` | `UUID` | `FK(property_memberships.id), NULLABLE` | The membership this invitation created or reopened (API `invited_email`; for `STAFF`, `accepted_user_id` plays this part); `NULL` for `STAFF` and when acceptance changed nothing |
| `applied` | `BOOLEAN` | `NULLABLE` | Set with `accepted_at`: whether acceptance changed anything |
| `locale` | `VARCHAR(8)` | `NULLABLE, CHECK IN ('et', 'ru', 'en')` | The language picked for the invitation (R4a); `NULL`: none picked. The API offers only `DEFAULT_LOCALE` and `en` |
| `send_due_at` | `TIMESTAMPTZ` | `NULLABLE` | Set while its e-mail is queued (R4a): when the next attempt is due; a worker that claims it moves it forward by the lease (6 minutes, longer than a batch of timed-out sends), so a crashed attempt is due again. `NULL` once sent (API `delivery: SENT`) and for rows older than migration 032 |
| `send_attempts` | `SMALLINT` | `NOT NULL, DEFAULT 0` | Attempts since it was last queued; the record of a result is fenced on it |
| `send_failures` | `SMALLINT` | `NOT NULL, DEFAULT 0` | Refusals of the mail server in a row (migration 035), for the retry delays; at 8 the queue gives up (`send_due_at` `NULL`, API `delivery: FAILED`); a success or a resend sets it to 0. No working e-mail at all does not count |

- `ck_auth_invitations_target`: `apartment_id IS NOT NULL` exactly when `kind IN ('OWNER', 'TENANT')`, and `building_role IS NOT NULL` exactly when `kind = 'STAFF'`.
- Partial unique index `uq_auth_invitations_open`: `UNIQUE NULLS NOT DISTINCT (kind, email, apartment_id, building_role) WHERE accepted_at IS NULL`. One open invitation per target, from anyone. A new invitation for a target whose open one has expired replaces it in the same transaction.
- Partial index `ix_auth_invitations_send_due`: `(send_due_at) WHERE send_due_at IS NOT NULL`, for the queue worker. It claims due rows of unexpired, unaccepted invitations with `FOR UPDATE SKIP LOCKED`, oldest first, and at most as many as the pacing still allows: `AUTH_INVITATION_MAILS_PER_HOUR` minus the `INVITATION_MAIL` rows of `auth_attempts` within the last hour (one per e-mail the queue sent). Accepting clears `send_due_at`.
- Partial index `ix_auth_invitations_open_tenants`: `(apartment_id) WHERE kind = 'TENANT' AND accepted_at IS NULL`, for the tenant limit. The limit counts unexpired rows together with the active tenant memberships, under a lock on the apartment's row (`SELECT … FOR UPDATE` through `BuildingService.lock_apartment`).

### Table: `auth_tokens`
*(One-time links. The plain token exists only in the e-mail and in memory while it is sent.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `purpose` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('MAGIC_LINK', 'INVITATION', 'REGISTRATION')` | `…/magic-link/redeem` accepts `MAGIC_LINK` and `INVITATION`, `…/registration` only `REGISTRATION`, `…/invitations/accept` only `INVITATION` |
| `token_hash` | `VARCHAR(64)` | `NOT NULL, UNIQUE` | Keyed hash of the 32 random bytes |
| `user_id` | `UUID` | `FK(core_users.id), NULLABLE, INDEX` | Set exactly for `MAGIC_LINK` |
| `invitation_id` | `UUID` | `FK(auth_invitations.id) ON DELETE CASCADE, NULLABLE, INDEX` | Set exactly for `INVITATION` and `REGISTRATION` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL, INDEX` | 15 minutes (`MAGIC_LINK`), the invitation's `expires_at` (`INVITATION`), 30 minutes (`REGISTRATION`) |
| `used_at` | `TIMESTAMPTZ` | `NULLABLE` | A used token is rejected |

- **The invitation token's life:**
  - It is used up only when the invitation is accepted (registration or accept).
  - Each redeem that answers `REGISTRATION_REQUIRED` deletes the invitation's previous `REGISTRATION` token and creates a new one.
  - A resend deletes all the invitation's tokens and creates a new `INVITATION` token.
  - At most one `INVITATION` token per invitation (partial unique index `uq_auth_tokens_invitation_link` on `(invitation_id) WHERE purpose = 'INVITATION'`).
- `ck_auth_tokens_owner`: `user_id` is set exactly for `MAGIC_LINK`, `invitation_id` exactly for the other purposes.

### Table: `auth_join_codes` (epic E13 R4c)
*(Join codes on paper: docs/API.md section 7. Only a keyed hash; the code itself exists only in the answer that issued it.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NOT NULL, INDEX` | |
| `code_hash` | `VARCHAR(64)` | `NOT NULL, UNIQUE` | Keyed hash (`AUTH_HASH_SECRET`) of `join:<normalised code>` |
| `created_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | The chairman who issued it |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | `created_at + AUTH_JOIN_CODE_DAYS` |
| `used_at` | `TIMESTAMPTZ` | `NULLABLE` | Set in the transaction that stores the join request |
| `cancelled_at` | `TIMESTAMPTZ` | `NULLABLE` | |

- A code is usable while `used_at` and `cancelled_at` are `NULL` and `expires_at` is in the future; using it is one `UPDATE … WHERE` those conditions hold, so it works once under concurrency.

### Table: `auth_join_requests` (epic E13 R4c)
*(A request waiting for the chairman. It holds personal data only until the decision: then the row is deleted.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NOT NULL, INDEX` | |
| `code_id` | `UUID` | `FK(auth_join_codes.id) ON DELETE SET NULL, NULLABLE, UNIQUE` | The code it used up |
| `full_name` | `VARCHAR(200)` | `NOT NULL` | As typed; shown to the chairman only |
| `phone` | `VARCHAR(32)` | `NOT NULL` | E.164 form (`+37257654321`); migration 036 converted the existing rows and deleted the requests whose phone was not a valid number, each with an `EXPIRED` decision |
| `email` | `VARCHAR(255)` | `NOT NULL` | Canonical form |
| `locale` | `VARCHAR(8)` | `NULLABLE, CHECK IN ('et', 'ru', 'en')` | The language of the join page |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

### Table: `auth_join_decisions` (epic E13 R4c)
*(What was decided about a join request, without personal data, for the chairman and the board.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL, INDEX` | |
| `apartment_id` | `UUID` | `FK(property_apartments.id) ON DELETE SET NULL, NULLABLE` | |
| `outcome` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('CONFIRMED', 'REJECTED', 'EXPIRED')` | |
| `decided_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | `NULL` for `EXPIRED` |
| `decided_at` | `TIMESTAMPTZ` | `NOT NULL` | |

### Table: `auth_access_mails` (epic E16)
*(The e-mails of ending owner access, sent and retried by the invitation queue; the address is read from the account at the moment of sending, never stored here.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `kind` | `VARCHAR(16)` | `NOT NULL, CHECK` | `PROPOSED`, `ENDED`, `OWNER_ADDED` |
| `user_id` | `UUID` | `FK(core_users.id), NOT NULL, INDEX` | The recipient |
| `apartment_id` | `UUID` | `FK(property_apartments.id), NOT NULL` | The object named in the e-mail |
| `end_request_id` | `UUID` | `FK(property_membership_end_requests.id), NULLABLE, INDEX` | For `PROPOSED` and `ENDED` after a confirmation |
| `close_due_at` | `TIMESTAMPTZ` | `NULLABLE` | The erasure date named in an `ENDED` e-mail |
| `due_at` | `TIMESTAMPTZ` | `NOT NULL, INDEX` | When the next attempt is due |
| `attempts` | `INTEGER` | `NOT NULL, DEFAULT 0` | |
| `sent_at` | `TIMESTAMPTZ` | `NULLABLE` | `NULL` while not sent |
| `outcome` | `VARCHAR(16)` | `NOT NULL, DEFAULT 'DUE', CHECK` | `DUE`, `SENT`, `NO_ADDRESS` (the account has no e-mail any more) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | When the change happened; the dates in the text (14 days on) count from it |

Kept 90 days after it was sent or found no address (the clean-up), and while its request is still
pending, so the board sees whether e-mail 1 went out while a request is open.

### Table: `auth_attempts`
*(Limits counted across processes, like `notif_link_attempts`.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `kind` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('MAGIC_LINK', 'REDEEM', 'PASSWORD', 'INVITATION', 'BULK_INVITATION', 'INVITATION_MAIL', 'JOIN')` | `BULK_INVITATION` (R4a): one row per invitation of a bulk send or of "resend expired", for the building limit of twice the number of apartments per 24 hours. `INVITATION_MAIL` (R4a): one row per invitation e-mail the queue sent, for its pacing. `JOIN` (R4c): one row per lookup or submit of the public join page, by IP address. A confirmed join request adds a `BULK_INVITATION` row |
| `subject_hash` | `VARCHAR(64)` | `NOT NULL` | Keyed hash of what is counted: `email:<canonical e-mail>`, `ip:<address>`, `pair:<e-mail>\|<address>`, `user:<inviter id>`, `building:<building id>` (`BULK_INVITATION`) or `queue:invitation-mails` (`INVITATION_MAIL`); an IPv6 address counts by its /64 |
| `succeeded` | `BOOLEAN` | `NOT NULL` | |
| `attempted_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `INDEX` | `(kind, subject_hash, attempted_at)` | | |

**Retention** (the `auth` clean-up loop, hourly):
- attempts older than 24 hours;
- used or expired tokens;
- sessions expired or revoked more than 7 days ago (their refresh tokens cascade);
- open invitations whose `expires_at` is more than 30 days ago (one that no longer applies expires like any other);
- join codes used, cancelled or expired more than 30 days ago (R4c); a join request older than 30 days, with an `EXPIRED` row in `auth_join_decisions` (R4c). Decisions are kept;
- accepted invitations with a `membership_id`: 30 days after that membership ended (`PeopleService.membership_end_times`); an applied `STAFF` invitation (API `invited_email` of `GET /auth/users`): kept while `accepted_user_id` is active and holds that `building_role` (`PeopleService.building_roles`), then deleted by the next run; all other accepted invitations (`applied = false`): 30 days after acceptance.

---

## 8. Module: `governance` (epic E3 part A: informative polls)

*Design: [docs/epics/E3_GOVERNANCE_VOTING.md](epics/E3_GOVERNANCE_VOTING.md) section 3. Tables since
task V1 (migration 015). Polls, questions and the electorate carry `building_id`; options,
ballots and answers are tied to their poll by composite foreign keys, so every row stays in its
poll's building, as in `comm_*`.*

Enums (each a named `CHECK (… IN (…))`):
- poll `kind`: `INFORMATIVE` (`DECISION` comes with part B, in a migration);
- poll `status`: `DRAFT`, `OPEN`, `CLOSED`, `CANCELLED` (stored `CLOSED` only when the board closed
  early; a passed `closes_at` makes an open poll closed without a write);
- `eligibility`: `RESIDENTS`, `OWNERS`; `unit`: `APARTMENT`, `PERSON`;
- `answer_mode`: `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `OWN_VALUE`; `value_type`: `TEXT`, `NUMBER`,
  `DATE`.

### Table: `gov_polls`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL, INDEX` | |
| `created_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | The board member who created it (never returned) |
| `kind` | `VARCHAR(16)` | `NOT NULL` | Enum |
| `title` | `VARCHAR(255)` | `NOT NULL` | Not blank |
| `description` | `TEXT` | `NOT NULL, DEFAULT ''` | At most 5000 characters (API) |
| `target_scope`, `target_entrance`, `target_apartment_ids`, `target_kinds` | as `comm_posts` | | The same target rules and the same consistency check (`ck_gov_polls_target_consistent`); `target_kinds` since migration 038 |
| `eligibility` | `VARCHAR(16)` | `NOT NULL` | Enum |
| `unit` | `VARCHAR(16)` | `NOT NULL` | Enum |
| `status` | `VARCHAR(16)` | `NOT NULL, DEFAULT 'DRAFT'` | Enum |
| `closes_at` | `TIMESTAMPTZ` | `NOT NULL` | Deadline |
| `opened_at`, `closed_at`, `cancelled_at` | `TIMESTAMPTZ` | `NULLABLE` | Set by the transitions; `ck_gov_polls_status_times`: `DRAFT` has none, `OPEN` has `opened_at` only, `CLOSED` has `opened_at` and `closed_at`, `CANCELLED` has `opened_at` and `cancelled_at` |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `UNIQUE` | `(id, building_id)` | | Target of the composite foreign keys |

### Table: `gov_poll_questions`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `poll_id` | `UUID` | `NOT NULL`; `FK(poll_id, building_id) -> gov_polls ON DELETE CASCADE` | |
| `building_id` | `UUID` | `NOT NULL` | |
| `position` | `INTEGER` | `NOT NULL`, `> 0` | `UNIQUE (poll_id, position)` |
| `text` | `VARCHAR(500)` | `NOT NULL` | Not blank |
| `answer_mode`, `value_type` | `VARCHAR(16)` | `NOT NULL` | Enums |
| `required` | `BOOLEAN` | `NOT NULL` | |
| `min_choices`, `max_choices` | `INTEGER` | `NULLABLE` | Set exactly for `MULTIPLE_CHOICE`, `1 <= min <= max` (`ck_gov_poll_questions_choices`) |
| `min_value`, `max_value` | `VARCHAR(32)` | `NULLABLE` | Canonical value strings (a decimal or a date); only for `OWN_VALUE` with `NUMBER` or `DATE` |
| `UNIQUE` | `(id, poll_id)` | | Target of the option and answer foreign keys |

### Table: `gov_poll_options`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `question_id`, `poll_id` | `UUID` | `NOT NULL`; `FK(question_id, poll_id) -> gov_poll_questions ON DELETE CASCADE` | |
| `position` | `INTEGER` | `NOT NULL`, `> 0` | `UNIQUE (question_id, position)` |
| `value` | `VARCHAR(200)` | `NOT NULL` | The canonical value string; `UNIQUE (question_id, value)` (exact, so text options are case-sensitive) |
| `INDEX` | `(poll_id)` | | Loading a poll's options |
| `UNIQUE` | `(id, question_id)` | | Target of the answer foreign key |

### Table: `gov_poll_electorate`
The units fixed when the poll opened (docs/epics/E3_GOVERNANCE_VOTING.md 3.3).
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `poll_id`, `building_id` | `UUID` | `NOT NULL`; `FK(poll_id, building_id) -> gov_polls ON DELETE CASCADE` | |
| `apartment_id` | `UUID` | `NULLABLE`; `FK(apartment_id, building_id) -> property_apartments` | Set exactly for unit `APARTMENT` |
| `user_id` | `UUID` | `NULLABLE`; `FK(core_users.id)` | Set exactly for unit `PERSON` |
| `weight` | `NUMERIC(12, 6)` | `NOT NULL, DEFAULT 1` | Always 1 in part A |
| `UNIQUE` | `(poll_id, apartment_id)`, `(poll_id, user_id)`, `(id, poll_id)` | | `ck_gov_poll_electorate_one_unit`: exactly one of `apartment_id` and `user_id` is set |

### Table: `gov_ballots`
One per unit; the current answers.
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `poll_id` | `UUID` | `NOT NULL, INDEX` | The poll of the unit (part of the foreign key below); `UNIQUE (id, poll_id)` |
| `elector_id` | `UUID` | `NOT NULL, UNIQUE`, `FK(elector_id, poll_id) -> gov_poll_electorate(id, poll_id) ON DELETE CASCADE` | The unit, of the same poll |
| `cast_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | Who gave the current answers (never returned) |
| `revision` | `INTEGER` | `NOT NULL, > 0` | 1, then +1 per change |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |

### Table: `gov_ballot_answers`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `ballot_id` | `UUID` | `NOT NULL, INDEX`; `FK(ballot_id, poll_id) -> gov_ballots(id, poll_id) ON DELETE CASCADE` | |
| `question_id`, `poll_id` | `UUID` | `NOT NULL`, `FK(question_id, poll_id) -> gov_poll_questions` | |
| `option_id` | `UUID` | `NULLABLE`, `FK(option_id, question_id) -> gov_poll_options` | A chosen option (one row per option) |
| `value` | `TEXT` | `NULLABLE` | An own value (canonical string) |
| | | `ck_gov_ballot_answers_one_kind` | Exactly one of `option_id` and `value`; `UNIQUE (ballot_id, question_id, option_id)` |
| `UNIQUE INDEX` | `uq_gov_ballot_answers_own_value (ballot_id, question_id) WHERE option_id IS NULL` | | One own value per question and ballot |
| `INDEX` | `ix_gov_ballot_answers_question_option (question_id, option_id)` | | Foreign-key checks and counting results |

### Table: `gov_ballot_revisions`
Every version of a ballot, for official decisions later; never returned in part A.
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `ballot_id` | `UUID` | `NOT NULL`, `FK -> gov_ballots ON DELETE CASCADE` | |
| `revision` | `INTEGER` | `NOT NULL` | `UNIQUE (ballot_id, revision)` |
| `cast_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `answers` | `JSONB` | `NOT NULL` | `[{"question_id", "option_ids", "value"}]` after the check (canonical values); the same answers again add no revision |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

One person adds at most 10 changes (revisions after the first) of a ballot in 24 hours
(docs/API.md section 8).

### Table: `gov_poll_results` (migration 048, backend task 018)
*(The totals of a closed poll, computed at the first read after closing, under the poll's
row lock, and kept: a closed poll does not change. Computed again only when a release changed
their shape; not stored while the installation is read-only.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `poll_id` | `UUID` | `PK`, `FK -> gov_polls ON DELETE CASCADE` | |
| `results` | `JSONB` | `NOT NULL` | `{"board": <PollResults>, "everyone": <PollResults>}`: the board's totals with the own-value texts, and everyone else's without |
| `computed_at` | `TIMESTAMPTZ` | `NOT NULL` | |

---

## 9. Module `building_settings`: building settings (epic E9, task I0)

*Settings of the association, changed by the chairman in the app (docs/API.md section 9). Like
`core_domain_events`, these tables belong to the module `building_settings` (`src/modules/building_settings/`, in `src/core` until issue #205, so the `core_` prefix);
each module declares its own settings in code (key, type, default, bounds), so a new setting
needs no migration and the settings module never knows another module's rules. Migration 017.*

### Table: `core_building_settings`
*(Only the settings the chairman changed; a missing row means the default.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `building_id` | `UUID` | `PK`, `FK(property_buildings.id) ON DELETE CASCADE` | |
| `key` | `VARCHAR(64)` | `PK` | A declared key, e.g. `issues.urgent_enabled`. Rows of a key that is no longer declared are ignored |
| `value` | `JSONB` | `NOT NULL` | A JSON integer, boolean or (for a `URL` setting, since E13 R4c) string, checked against the declaration on every write |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `updated_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who set the current value (never returned by the API) |

### Table: `core_building_setting_changes`
*(The log of changes, kept forever: a few rows a year.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id) ON DELETE CASCADE, NOT NULL` | |
| `key` | `VARCHAR(64)` | `NOT NULL` | |
| `old_value` | `JSONB` | `NULLABLE` | `NULL`: it was the default |
| `new_value` | `JSONB` | `NULLABLE` | `NULL`: reset to the default |
| `changed_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | |
| `changed_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- `ix_core_building_setting_changes_building_time`: `(building_id, changed_at)`.
- A `PUT` writes its rows and their log entries in one transaction, under a transaction-scoped
  advisory lock on the building (`core:settings:<building_id>`), so two changes of the same
  setting, also its first ones, are logged in order with their real old values.
- Seeding (`src/app/seed.py`) writes no settings: the demo uses the defaults.

---

## 10. Module: `issues` (epic E9: the building issue tracker)

*Design: docs/epics/E9_ISSUE_TRACKER.md. API: docs/API.md section 10. Migration 018 (task I1).
Users and apartments are referenced by id only; names and badges come from the property services.*

### Table: `iss_issues`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `reporter_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | Never returned except as the board's badge |
| `reporter_apartment_id` | `UUID` | `FK(property_apartments.id), NULLABLE` | The apartment the report came from (the limits); `NULL` for the board without one |
| `category` | `VARCHAR(32)` | `NOT NULL, CHECK` | `LIGHTING`, `DOORS_AND_LOCKS`, `LIFT`, `HEATING`, `WATER_AND_SEWAGE`, `ELECTRICITY`, `CLEANING`, `WASTE`, `YARD`, `ROOF_AND_FACADE`, `OTHER` |
| `entrance` | `INTEGER` | `NULLABLE, CHECK > 0` | `NULL`: yard, roof or the whole building |
| `place` | `VARCHAR(200)` | `NOT NULL, CHECK not blank` | |
| `title` | `VARCHAR(120)` | `NOT NULL, CHECK not blank` | |
| `description` | `TEXT` | `NOT NULL, DEFAULT ''` | Up to 2000 characters (checked by the API) |
| `urgent` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | Cleared by the board for a false alarm (task I2) |
| `reported_urgent` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | As reported, never changed: a cleared flag still counts for `issues.urgent_per_apartment_per_day` |
| `status` | `VARCHAR(32)` | `NOT NULL, CHECK` | `REPORTED`, `IN_PROGRESS`, `WAITING_FOR_CONTRACTOR`, `RESOLVED`, `DUPLICATE`, `DECLINED`, `WITHDRAWN` |
| `duplicate_of_id` | `UUID` | `FK(iss_issues.id), NULLABLE` | Set exactly for `DUPLICATE` (task I2) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `ended_at` | `TIMESTAMPTZ` | `NULLABLE` | Set exactly for the ended statuses `RESOLVED`, `DUPLICATE`, `DECLINED`, `WITHDRAWN` |

- `ck_iss_issues_ended`: `ended_at` is set if and only if the status is an ended one;
  `ck_iss_issues_duplicate`: `duplicate_of_id` is set if and only if the status is `DUPLICATE`.
- `ix_iss_issues_building_status`: `(building_id, status)`, for the list;
  `ix_iss_issues_apartment_created`: `(reporter_apartment_id, created_at)`, for the limits.
- The limits are checked under a transaction-scoped advisory lock on the apartment, so two
  reports at the same moment cannot both pass the last free slot.

### Table: `iss_followers`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `issue_id` | `UUID` | `PK`, `FK(iss_issues.id) ON DELETE CASCADE` | |
| `user_id` | `UUID` | `PK`, `FK(core_users.id)` | The reporter (from the start) or someone who pressed "+1"; never returned |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

### Table: `iss_status_changes`
*(The timeline and the board's action log; one row per status change (the first is `REPORTED`)
and per cleared urgent flag.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `issue_id` | `UUID` | `FK(iss_issues.id) ON DELETE CASCADE, NOT NULL, INDEX` | |
| `from_status` | `VARCHAR(32)` | `NULLABLE` | `NULL` for the first row |
| `to_status` | `VARCHAR(32)` | `NOT NULL` | For `URGENT_CLEARED` the status at that moment |
| `action` | `VARCHAR(32)` | `NOT NULL, DEFAULT 'STATUS', CHECK IN ('STATUS', 'URGENT_CLEARED')` | `URGENT_CLEARED` is shown to the board only (task I2) |
| `changed_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | Shown to the board only, as a privacy badge (task I2) |
| `changed_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- Migration 019 (task I3) adds `ISSUE_REPORTED`, `ISSUE_URGENT` and `ISSUE_STATUS_CHANGED` to
  the `event_type` checks of `notif_preferences` and `notif_deliveries`, and `issue` to
  `subject_type` (section 5).
- Seeding (`src/app/seed.py`) adds two demo issues (task I1): an open one with a "+1" and a
  withdrawn one.
- A status change locks the issue (`FOR UPDATE`); marking a duplicate also locks the original, the
  two rows in id order, so two board members merging in opposite directions cannot deadlock or
  make a cycle.
- **Photos** (task I4, epic E11 F2) are rows of `core_files` (section 12) with `purpose`
  `issue_photo` and `owner_ref` = the issue's id; the module has no table of its own for them.
  Adding a photo locks the issue (`FOR UPDATE`) and counts its photos again, so two parallel
  uploads cannot make a fourth. When an issue is resolved the module sets `delete_after` to
  `ended_at` + 30 days and clears it when the issue is reopened; when it ends otherwise
  (`DUPLICATE`, `DECLINED`, `WITHDRAWN`) it deletes the photos at once (`deleted_at`, purged after
  14 days like every deleted file).

---

## 11. Module: `maintenance` (epic E10: the maintenance calendar and log)

*Design: docs/epics/E10_MAINTENANCE_CALENDAR.md. API: docs/API.md section 11. Migration 020.
Users are referenced by id only; names come from the property services.*

### Table: `maint_tasks`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `title` | `VARCHAR(120)` | `NOT NULL, CHECK not blank` | |
| `instructions` | `TEXT` | `NOT NULL, DEFAULT ''` | Board-only notes, up to 4000 characters (checked by the API) |
| `period_unit` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('DAY', 'MONTH', 'YEAR')` | |
| `period_count` | `INTEGER` | `NOT NULL, CHECK BETWEEN 1 AND 3650` | Bounds per unit checked by the API |
| `lead_days` | `INTEGER` | `NOT NULL, CHECK BETWEEN 0 AND 90` | |
| `anchor_date` | `DATE` | `NOT NULL` | Occurrence k falls on anchor + k periods |
| `anchor_day` | `INTEGER` | `NOT NULL, CHECK BETWEEN 1 AND 31` | The rhythm's day of the month, clamped in shorter months; kept when a new period re-anchors on a clamped date |
| `status` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('ACTIVE', 'PAUSED', 'ARCHIVED')` | |
| `notice_title` | `VARCHAR(255)` | `NULLABLE` | The residents' notice; all `notice_*` columns are set together or not at all |
| `notice_body` | `TEXT` | `NULLABLE` | |
| `notice_category` | `VARCHAR(50)` | `NULLABLE` | A post category |
| `notice_target_scope` | `VARCHAR(32)` | `NULLABLE` | Target as for `comm_posts`, the same consistency check |
| `notice_target_entrance` | `INTEGER` | `NULLABLE` | |
| `notice_target_apartment_ids` | `JSONB` | `NULLABLE` | Canonical lowercase UUID strings, as for posts (`ck_maint_tasks_notice_target`; the element check since migration 039) |
| `notice_target_kinds` | `JSONB` | `NULLABLE` | The kinds of a `KINDS` notice (migration 038), validated by `ck_maint_tasks_notice_target` as for posts |
| `notice_comments_enabled` | `BOOLEAN` | `NULLABLE` | |
| `created_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `updated_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `archived_at` | `TIMESTAMPTZ` | `NULLABLE` | Set exactly when `ARCHIVED` |

- `ix_maint_tasks_building_status`: `(building_id, status)`.
- `ck_maint_tasks_notice_target`: the target check of `comm_posts` (`ck_comm_posts_target_consistent`) on the `notice_target_*` columns, or all of them `NULL`. Since migration 039 it also requires every element of an `APARTMENT_LIST` to be a canonical lowercase UUID string, as for posts and polls: the service reads the list with `uuid.UUID`, so one bad element would break every read of the task. The three checks are built by one function, `target_check_sql` in `property/schemas.py` (issue #201).

### Table: `maint_occurrences`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `task_id` | `UUID` | `FK(maint_tasks.id), NOT NULL` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `seq` | `INTEGER` | `NOT NULL, CHECK >= 0` | k of the schedule from the task's current anchor |
| `due_date` | `DATE` | `NOT NULL` | |
| `status` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('OPEN', 'DONE', 'SKIPPED', 'CANCELLED')` | |
| `closed_at` | `TIMESTAMPTZ` | `NULLABLE` | Set exactly when not `OPEN` |
| `published_at` | `TIMESTAMPTZ` | `NULLABLE` | Task M2: when the board topic went out |
| `board_post_id` | `UUID` | `NULLABLE` | Task M2: the board topic (`comm_posts.id`, no FK across modules) |
| `notice_post_id` | `UUID` | `NULLABLE` | Task M2: the residents' notice |
| `notice_failed` | `BOOLEAN` | `NOT NULL, DEFAULT FALSE` | Task M2: the notice target was no longer valid |
| `last_reminded_on` | `DATE` | `NULLABLE` | Task M2: the local date of the last publication or reminder |
| `next_remind_on` | `DATE` | `NULLABLE` | Task M2: the local date of the next overdue reminder (the day after the due date, then every N days); the publisher selects only rows due today |
| `reminder_count` | `INTEGER` | `NOT NULL, DEFAULT 0` | Task M2: overdue reminders sent |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- `uq_maint_occurrences_one_open`: unique `(task_id) WHERE status = 'OPEN'`.
- `ix_maint_occurrences_open_due`: `(due_date) WHERE status = 'OPEN'` and
  `ix_maint_occurrences_open_remind`: `(next_remind_on) WHERE status = 'OPEN'`, for the publisher
  (M2), which reads its candidates in pages so a long list never hides the last ones.

### Table: `maint_log_entries`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `task_id` | `UUID` | `FK(maint_tasks.id), NOT NULL` | |
| `occurrence_id` | `UUID` | `FK(maint_occurrences.id), NOT NULL, UNIQUE` | |
| `kind` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('DONE', 'SKIPPED')` | |
| `closed_on` | `DATE` | `NOT NULL` | The done date, or the skip date |
| `note` | `VARCHAR(1000)` | `NOT NULL, DEFAULT ''` | Required (not blank) for `SKIPPED`, checked by the API |
| `cost` | `NUMERIC(12,2)` | `NULLABLE, CHECK >= 0` | Only for `DONE` (`ck_maint_log_entries_cost_done`) |
| `recorded_by_user_id` | `UUID` | `FK(core_users.id), NOT NULL` | |
| `updated_by_user_id` | `UUID` | `FK(core_users.id), NULLABLE` | |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- `ix_maint_log_entries_building_closed`: `(building_id, closed_on)`;
  `ix_maint_log_entries_task_closed`: `(task_id, closed_on)`.
- Every write to a task or its occurrences locks the task row (`FOR UPDATE`), so two board
  members closing the same occurrence get one entry and one `409 OCCURRENCE_CLOSED`; an edit of a
  log entry locks that entry.
- **Publishing (task M2):** the publisher locks a task with `FOR UPDATE SKIP LOCKED` (a task
  being changed is taken on the next run), checks the occurrence again and writes its posts and
  the `published_at` / `board_post_id` / `notice_post_id` / `last_reminded_on` marks in one
  transaction per task, so two workers never publish twice.
- Migration 021 (task M3) adds `MAINTENANCE_DUE` and `NOTICE_PUBLISHED` to the `event_type`
  checks of `notif_preferences` and `notif_deliveries`, and `maintenance_task` to `subject_type`
  (section 5).
- **`comm_posts.origin`** (task M2, migration 020): `VARCHAR(32) NULLABLE, CHECK IN
  ('MAINTENANCE')`; set only by the service for posts the maintenance calendar publishes.

---

## 12. Module `files`: file storage (epic E11, task F1)

*Uploaded files of every module (docs/epics/E11_FILE_STORAGE.md). Like the building settings,
the table belongs to the module `files` (`src/modules/files/`, in `src/core` until issue #205, so the `core_` prefix); a module keeps no copy of it and
reaches its files only through the `FileStore` port with the `purpose` and the `owner_ref` it
expects. The bytes live on disk, never in the database. Migration 022.*

### Table: `core_files`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Also the name of the file's directory on disk |
| `building_id` | `UUID` | `FK(property_buildings.id) ON DELETE CASCADE, NOT NULL` | The association whose quota it uses |
| `purpose` | `VARCHAR(32)` | `NOT NULL, CHECK` | `issue_photo`, `document` (migration 023; more with later tasks: meter photos, ballots) |
| `owner_ref` | `UUID` | `NOT NULL` | The id of what the file belongs to in its module (for `issue_photo`: the issue). No foreign key: core does not know module tables |
| `content_type` | `VARCHAR(64)` | `NOT NULL` | Chosen by the server from a fixed list (`image/webp` for photos), never taken from the client |
| `width`, `height` | `INTEGER` | `NULLABLE, CHECK > 0` | Size of the main variant of an image, for the layout of the client |
| `size_bytes` | `BIGINT` | `NOT NULL, CHECK > 0` | All variants together, as stored; what the quota counts |
| `sha256` | `VARCHAR(64)` | `NOT NULL` | Of the main variant, for the corruption check of the janitor |
| `created_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who uploaded it. **Never returned by the store**; whether anyone may learn it is the module's rule |
| `idempotency_key` | `VARCHAR(64)` | `NULLABLE` | The client's `Idempotency-Key` of the upload |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `delete_after` | `TIMESTAMPTZ` | `NULLABLE` | The end of the retention; set and cleared by the module (for `issue_photo`: when the issue ends or is reopened) |
| `deleted_at` | `TIMESTAMPTZ` | `NULLABLE` | Set when deleted (by a person or by the retention); the file is hidden at once |
| `purge_after` | `TIMESTAMPTZ` | `NULLABLE` | `deleted_at` + 14 days: the janitor erases the blob, then the row |

- `CHECK ((deleted_at IS NULL) = (purge_after IS NULL))`.
- `ix_core_files_owner`: `(purpose, owner_ref)`; `ix_core_files_building`: `(building_id)`;
  `ix_core_files_creator_time`: `(created_by_user_id, created_at)` (the daily byte limit).
- `uq_core_files_idempotency`: `UNIQUE (created_by_user_id, idempotency_key) WHERE
  idempotency_key IS NOT NULL`: a repeated upload finds the file of the first one.
- `ix_core_files_expiring`: `(delete_after) WHERE deleted_at IS NULL AND delete_after IS NOT
  NULL`; `ix_core_files_purge`: `(purge_after) WHERE purge_after IS NOT NULL` (the janitor).
- **On disk** (`FILES_DIR`, `/opt/aap/<env>/files` on the VPS): `blobs/<first 2 characters of
  id>/<id>/` with `display.webp` and `thumb.webp` for a photo or `original.pdf` for a document,
  and `tmp/`. A blob never changes
  after it is written. It is written (temporary file, `fsync`, rename, `fsync` of the directory)
  before its row is inserted, so a crash leaves at most a blob without a row (the janitor removes
  it), never a row without a blob.
- The quota counts the live rows (`deleted_at IS NULL`): deleting frees room at once. Deleted
  rows not purged yet of a class (photos, documents) may add up to at most that class's room once
  more (they still use the disk), so deleted photos never block documents (backend task 018).
  `python -m src.modules.files erase-deleted` purges every deleted row at once.

### Table: `core_file_upload_failures` (migration 048, backend task 018)
*(Uploads that failed by the client's doing, counted against 20 per account in 24 hours. No file,
no name: who, when and the error code.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `user_id` | `UUID` | `FK(core_users.id) ON DELETE CASCADE, NOT NULL` | |
| `reason` | `VARCHAR(32)` | `NOT NULL` | The `error_code` of the failure, e.g. `UPLOAD_TIMEOUT` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- `ix_core_file_upload_failures_user_created`: `(user_id, created_at)`.
- The janitor deletes rows older than a day.

### Table: `core_file_alerts` (task F4, migration 024)
*(Which usage thresholds the board was told about, so each is told once.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `building_id` | `UUID` | `PK`, `FK(property_buildings.id) ON DELETE CASCADE` | |
| `threshold` | `INTEGER` | `PK, CHECK IN (70, 90)` | Percent of the room for files (the quota minus the reserve for official votes) |
| `reached_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- A row is inserted (and the event `StorageUsageHigh` stored with it) when a stored file brings
  the usage to the threshold; the janitor deletes it when the usage is 10 points below it again.
- Migration 024 also adds `STORAGE_ALMOST_FULL` to the `event_type` checks of
  `notif_preferences` and `notif_deliveries`, and `storage` to `subject_type` (section 5).

---

## 13. Module: `documents` (epic E11 task F3: documents of the association)

*Design: docs/epics/E11_FILE_STORAGE.md section 1a. API: docs/API.md section 13. Migration 023.
The PDF itself is a row of `core_files` (section 12) with `purpose` `document` and `owner_ref` =
the document's id; this table holds what the document is and who may see it.*

### Table: `doc_documents`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Also the `owner_ref` of its file |
| `building_id` | `UUID` | `FK(property_buildings.id), NOT NULL` | |
| `file_id` | `UUID` | `FK(core_files.id) ON DELETE SET NULL, NULLABLE` | The PDF; `NULL` once the file was purged after a delete |
| `title` | `VARCHAR(200)` | `NOT NULL, CHECK btrim <> ''` | Shown in the list and used for the download's file name |
| `category` | `VARCHAR(32)` | `NOT NULL, CHECK` | `ARTICLES`, `GENERAL_MEETING_MINUTES`, `BOARD_MINUTES`, `CONTRACT`, `INVOICE`, `FINANCIAL_REPORT`, `INSURANCE`, `HOUSE_RULES`, `OTHER` |
| `audience` | `VARCHAR(32)` | `NOT NULL, CHECK` | `EVERYONE`, `BOARD_AND_ACCOUNTANT`, `BOARD` |
| `document_date` | `DATE` | `NULLABLE` | The date of the document itself (a meeting, a contract), if given |
| `size_bytes` | `BIGINT` | `NOT NULL, CHECK > 0` | The PDF's size, for the list |
| `uploaded_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Shown to staff as a privacy badge only |
| `created_at`, `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | |
| `deleted_at` | `TIMESTAMPTZ` | `NULLABLE` | Set by the chairman's delete; a deleted document is hidden everywhere |
| `deleted_by_user_id` | `UUID` | `FK(core_users.id) ON DELETE SET NULL, NULLABLE` | Who deleted it (never returned by the API) |

- `ix_doc_documents_building_created`: `(building_id, created_at)`; `ix_doc_documents_file`:
  `(file_id)` (a purge sets it to `NULL`).
- A document whose file is gone (deleted, or expired in demo mode) is hidden like a deleted one.
- Seeding writes no documents.

## 14. Module: `chat` (the building chat, issue #142)

*API: docs/API.md section 14. Migration 026. Rows live at most 2 hours.*

### Table: `chat_messages`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PK, GENERATED ALWAYS AS IDENTITY` | The cursor of the API; taken under a lock per building, so it grows in the order messages are accepted |
| `building_id` | `UUID` | `FK(property_buildings.id) ON DELETE CASCADE, NOT NULL` | |
| `author_user_id` | `UUID` | `FK(core_users.id) ON DELETE CASCADE, NOT NULL` | Never returned; the API shows the privacy badge |
| `author_apartment_id` | `UUID` | `FK(property_apartments.id) ON DELETE CASCADE, NULLABLE` | The apartment whose privacy mode decides the badge |
| `body` | `VARCHAR(500)` | `NOT NULL, CHECK btrim <> ''` | Never logged |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | When the app accepted it (the app's clock, taken after the building's lock) |

- `ix_chat_messages_building_id`: `(building_id, id)` for the cursor; `ix_chat_messages_author_created`:
  `(author_user_id, created_at)` for the rate limits; `ix_chat_messages_created`: `(created_at)`
  for the purge.
- **The purge** (every minute, `CHAT_PURGE_ENABLED`) deletes every message older than 2 hours,
  every message of a building whose `chat.enabled` is not `true`, and every message written
  before the setting was last turned on (its `core_building_settings.updated_at`). Reads apply
  the same rule (`BuildingSettings.get_with_time`, and `BuildingSettings.holds_since` in the
  purge), so a message the purge has not reached yet is never shown.
- **Not in backups:** database backups (docs/BACKLOG.md B-3) leave out the data of this table
  (`pg_dump --exclude-table-data=chat_messages`), so a message never outlives its 2 hours there.
- Seeding writes no messages.

## 15. Module: `ai` (the AI layer, epic E15 task T1)

*Migration 040. The usage of the installation's AI provider, by capability (docs/ARCHITECTURE.md
section 17). Counts only: no text, no image, no answer of the provider.*

### Table: `ai_usage_months`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `capability` | `VARCHAR(32)` | `PK (with month), CHECK IN ('TRANSLATION')` | The capability; E6 adds its own |
| `month` | `DATE` | `PK (with capability), CHECK day = 1` | The first day of the UTC month |
| `units` | `BIGINT` | `NOT NULL, CHECK >= 0` | Units charged this month (characters for `TRANSLATION`) |
| `calls` | `INTEGER` | `NOT NULL, CHECK >= 0` | Calls to the provider this month |

### Table: `ai_user_usage`
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `user_id` | `UUID` | `PK (with capability, hour), FK(core_users.id) ON DELETE CASCADE` | Who asked; never exported or shown |
| `capability` | `VARCHAR(32)` | `PK, CHECK IN ('TRANSLATION')` | |
| `hour` | `TIMESTAMPTZ` | `PK, CHECK whole hour` | The UTC hour |
| `units` | `INTEGER` | `NOT NULL, CHECK >= 0` | Units charged in that hour |
| `calls` | `INTEGER` | `NOT NULL, CHECK >= 0` | Calls in that hour |

- **Charging** (`AiGate`): before a call, on the request's session and committed before the call, an
  atomic `INSERT ... ON CONFLICT DO UPDATE ... WHERE` per table checks the user's calls of the hour,
  the user's units of the UTC day (the sum of that day's hours) and the installation's units of the
  month against the limits; one refused limit rolls the charge back and answers `429`. The call is
  made after the commit, so a failed call still counts.
- Rows of `ai_user_usage` older than 2 days are deleted by the charge of the same user on the way
  (never another user's, so charges of different users do not lock each other) and by the hourly
  loop `ai/janitor.py` (`AI_JANITOR_ENABLED`, under `pg_try_advisory_xact_lock`). `ai_usage_months`
  keeps one small row per capability and month and is not cleaned.

## 16. Module: `translation` (epic E15 task T2)

*Migration 041. API: docs/API.md section 15.*

### Table: `trans_cache`
*(Translations of user content, shared by every reader of the entity. Resident content like their
sources: never logged.)*
| Column | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | |
| `entity_type` | `VARCHAR(16)` | `NOT NULL, CHECK IN ('POST', 'COMMENT', 'ISSUE', 'POLL')` | |
| `entity_id` | `UUID` | `NOT NULL` | No foreign key: the sources live in four modules; rows of a source that is gone are never served and expire |
| `target_locale` | `VARCHAR(2)` | `NOT NULL, CHECK IN ('en', 'et', 'ru')` | |
| `content_sha256` | `VARCHAR(64)` | `NOT NULL, CHECK ~ '^[0-9a-f]{64}$'` | SHA-256 (hex) of the source fields with their keys and order; the API's `content_version` |
| `prompt_version` | `VARCHAR(16)` | `NOT NULL` | Version of the instruction and checks; a new one makes new rows |
| `source_locale` | `VARCHAR(8)` | `NOT NULL, CHECK IN ('en', 'et', 'ru', 'other')` | The language the model found |
| `fields` | `JSONB` | `NOT NULL` | The translated fields by their keys (`title`, `body`, `description`, `question:<id>`, `option:<id>`); `{}` when the model found the text already in the target language |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | |

- `uq_trans_cache_key`: `UNIQUE (entity_type, entity_id, target_locale, content_sha256,
  prompt_version)`; `ix_trans_cache_created`: `(created_at)` for the expiry.
- **Single flight:** in the process (docs/ARCHITECTURE.md section 18): a second request for the
  same key waits for the first and reads its row; an insert of a key that exists is ignored
  (`ON CONFLICT DO NOTHING`).
- **Stale rows:** storing a translation of an entity deletes its rows with another
  `content_sha256` (in every language). A request that read the text just before an edit and
  stores just after it deletes the new version's rows; nothing wrong is ever served (the key has
  the hash), the next reader only pays for one more translation; accepted for the simpler
  rule. The loop `translation/janitor.py` (hourly, under `pg_try_advisory_xact_lock`) deletes
  rows older than `AI_TRANSLATION_CACHE_DAYS` (30).
- Seeding writes no rows.

# E17. Operations readiness

- **Phase:** 2. **Status:** done (2026-12-05); designed 2026-12-04; PR 1 (H1, H2) done (#254); PR 2 (H3, H4)
  done (#256); PR 3 (H5, H6) done (#258); PR 4 (R6, backups) done (#259); PR 5 (H7, H8) done
  (#261); PR 6 (H9) done (#262). **Epic issue:**
  [#253](https://github.com/Chemoday/apartment-association-platform/issues/253); tasks H1-H9 are
  issues #244-#252. Comes from a review of how installations are run, by the association's own
  admin and by an operator who runs many of them.
- **Goal:** an installation that another program can run safely: neighbours on one host cannot
  reach each other, containers hold no rights they do not use, a broken part of the backend is
  visible from outside, a start-up refuses loudly instead of looping, backups exist, and the
  interface an operator relies on (images, settings, commands, health) is written down and
  checked. Everything stays general-purpose: the simple install (`install/`) keeps working and
  gains the same protections.

## 1. Scope

**What it is:** hardening and contracts of one installation. **What it is not:** a tool that runs
many installations. That tooling stays outside this repository; this epic only gives it, and the
association's own admin, a stable and safe interface.

**Problems found (2026-12-04), each checked against the code:**

| # | Problem | Where |
| --- | --- | --- |
| 1 | Every installation on a host joins one network `aap-edge`, and the backend trusts `X-Forwarded-For` from any peer (`FORWARDED_ALLOW_IPS: "*"`). A compromised backend of one environment reaches the other's backend directly and can rotate fake client addresses past its per-IP limits | `deploy/docker-compose.deploy.yml`; on the project's VPS dev and prod share the network |
| 2 | The database network is a normal bridge: the database can open connections to the internet | `deploy/docker-compose.deploy.yml` (`internal: {}`) |
| 3 | No container drops capabilities or sets `no-new-privileges` | both compose files |
| 4 | `postgres:16-alpine` and `caddy:2.8.4-alpine` are tags: a pull may silently bring another image, and a changed database image recreates the database container on the next deploy | compose files, `install/install.sh`, `deploy/bootstrap.sh` |
| 5 | `/health/ready` checks only `SELECT 1`; twelve background loops (outbox, notifications, invitation queue, ...) can stop without any sign | `src/core/health.py`, `src/main.py` |
| 6 | The start-up migrates before it checks the installation marker, without a lock timeout, and fails with exit code 1 whatever the reason; under `restart: unless-stopped` a refused marker loops forever | `entrypoint.sh`, `src/core/migrations.py` |
| 7 | Secrets reach the backend as environment variables: anything that can read the Docker API (even `inspect`) sees them | compose files, `src/core/config.py` |
| 8 | A release carries no image digest, no checksums and no signature | `.github/scripts/build-release.sh`, `.github/workflows/release.yml` |
| 9 | Operator commands have no machine-readable output; an e-mail address on the command line shows in the host's process list | `src/modules/auth/__main__.py`, `src/modules/property/__main__.py`, `src/app/filling` |

## 2. Owner decisions (2026-12-04)

1. Harden the backend first; the tooling for many installations comes after this epic.
2. Every change is general-purpose and keeps the simple install simple.
3. Health of each part of the backend is readable from outside, **only with a key**, and reading it
   costs almost nothing (H4).
4. Monitoring tools run next to the hosts without the Docker socket (it would expose the secrets
   of every container until H7).

## 3. Invariants (each one a test)

1. A backend is attached to exactly two networks: its own `private` (internal, no gateway) and
   its own edge network `aap-edge-<env>`. No edge network holds more than one backend.
2. The backend drops every capability and sets `no-new-privileges`; the database and the edge
   proxy set `no-new-privileges`; the edge proxy keeps only `NET_BIND_SERVICE`.
3. Every third-party image a host pulls at run time (the database, the edge proxy) is pinned by
   digest, and each image has one pin in the repository (scripts read it from the compose file).
   The base images of the app's own image, CI and the local compose file keep their tags.
4. `/health/detail` answers `404` without the key, never runs a probe, and computes its answer
   at most once per 30 seconds (H4).
5. A refused installation marker stops the start-up with its own exit code and is not retried by
   the deploy (H6).

## 4. Tasks

| Task | What | Pull request |
| --- | --- | --- |
| H1 ([#244](https://github.com/Chemoday/apartment-association-platform/issues/244)) | One edge network per installation (`aap-edge-<env>`); the database network internal (`private`) | PR 1 |
| H2 ([#245](https://github.com/Chemoday/apartment-association-platform/issues/245)) | Fewer rights for containers; third-party images pinned by digest | PR 1 |
| H3 ([#246](https://github.com/Chemoday/apartment-association-platform/issues/246)) | Every background loop records its last successful pass | PR 2 |
| H4 ([#247](https://github.com/Chemoday/apartment-association-platform/issues/247)) | `GET /health/detail` behind `HEALTH_TOKEN`: database, migrations, marker, each loop, probes that really run, the outbox; Docker checks every 2 minutes | PR 2 |
| H5 ([#248](https://github.com/Chemoday/apartment-association-platform/issues/248)) | The installation marker is checked before the migrations (owner, 2026-11-20) | PR 3 |
| H6 ([#249](https://github.com/Chemoday/apartment-association-platform/issues/249)) | A lock timeout for migrations, distinct exit codes of the start-up, the migration as its own deploy step | PR 3 |
| R6 | Backups (epic E13, R6; design B-3) | PR 4 |
| H7 ([#250](https://github.com/Chemoday/apartment-association-platform/issues/250)) | Secrets from files instead of environment variables | PR 5 |
| H8 ([#251](https://github.com/Chemoday/apartment-association-platform/issues/251)) | The release contract: `release.json`, `SHA256SUMS`, a signed image; `docs/CONTRACT.md` | PR 5 |
| H9 ([#252](https://github.com/Chemoday/apartment-association-platform/issues/252)) | Operator commands: one `--json` format and exit codes, `create-chairman --email -`, `test-mail` | PR 6 |

### H1. One edge network per installation

- The deploy compose file attaches the backend to `aap-edge-${APP_ENV}` (external) with the alias
  `aap-<env>-backend`. The project's VPS has `aap-edge-prod` and `aap-edge-dev`; an association's
  own VPS has `aap-edge-site`. Each network holds the edge proxy and one backend only, so the
  backend's trust in `X-Forwarded-For` from any peer (`FORWARDED_ALLOW_IPS: "*"`) is again
  "only the edge".
- The edge proxy joins the networks of its host from a layout file next to the edge compose file:
  `deploy/edge/networks.project.yml` (prod and dev, used by `bootstrap.sh`) and
  `deploy/edge/networks.site.yml` (site, used by `install.sh`).
- `deploy.sh` creates the network of its environment when it is missing and attaches a running
  edge proxy to it, so the first deploy after this change works before `bootstrap.sh` runs again.
- The database network becomes `private` with `internal: true`: the database has no route out;
  the backend still reaches mail servers and AI providers through its edge network. A new name
  for the former `internal`: Compose does not change the settings of a network that already
  exists (older versions keep it silently, newer ones may refuse), so only a new one is created
  internal.
- The old shared network `aap-edge` is left in place, so a rollback to an older release still
  starts; `uninstall.sh` removes both. Its removal is listed in section 5.
- **Applying it to the project's VPS** (host configuration as code):
  1. the merge deploys dev by CD; its `deploy.sh` creates `aap-edge-dev` and attaches the
     running edge proxy, so dev stays reachable;
  2. prod is promoted the usual way, which does the same for `aap-edge-prod`;
  3. `bootstrap.sh` of the merge commit runs as root ("Applying a change to a host" in
     docs/DEPLOYMENT.md): it recreates the edge proxy on `aap-edge-prod`, `aap-edge-dev` and
     `aap-edge` from `networks.project.yml`, so the attachment no longer lives only in the running
     container; until then `host/check.sh` reports the edge compose and networks files as
     `DIFF`;
  4. a line in `deploy/HOST_CHANGELOG.md`.

  Never run a `bootstrap.sh` from before this change on that host again: it would recreate the
  edge proxy on `aap-edge` only and cut dev and prod off until their next deploy.

### H2. Fewer rights, pinned images

- backend: `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]` (it runs as uid 1000 and
  needs none).
- database: `security_opt: [no-new-privileges:true]` only; its entrypoint must still change the
  owner of the data directory and switch to the `postgres` user.
- edge proxy: `cap_drop: [ALL]`, `cap_add: [NET_BIND_SERVICE]`, `no-new-privileges`.
- `postgres:16-alpine@sha256:...` and `caddy:2.8.4-alpine@sha256:...` in the compose files;
  `bootstrap.sh` and `install.sh` read the Caddy image from `deploy/edge/docker-compose.yml`.
  How to move a pin: docs/DEPLOYMENT.md "Resource limits and disk hygiene".

### H3. Every background loop records its last successful pass

- `src/core/heartbeat.py` holds one registry per app process. Each loop registers itself when it
  starts, with its own interval constant (`register("files-janitor", JANITOR_INTERVAL)`), and
  marks every pass that ended without an exception (`beat()`). A pass that did nothing because
  another process holds the loop's lock also counts: the loop is alive.
- A loop is **stale** when its last successful pass, or its start if it never had one, is older
  than three intervals and at least five minutes. Loops that are switched off by their setting
  never register and are not reported.
- The loops (the names of their asyncio tasks): `domain-event-relay`,
  `notifications-dispatcher`, `notifications-scheduler`, `maintenance-publisher`,
  `meters-period-opener`, `files-janitor`, `auth-cleanup`, `auth-invitation-queue`,
  `registry-watch`, `chat-purge`, `ai-janitor`, `translation-janitor`, the new
  `health-probe` (H4), and `operating-mode` (backend task 003, docs/ARCHITECTURE.md section 20).

### H4. `GET /health/detail` behind `HEALTH_TOKEN`, with probes that really run

The owner's rule (2026-12-04): health is checked by operations that really run, but an outside
request never makes the server do work. So the checks are of two kinds:

- **Passive:** the heartbeats of H3. A pass of a loop is real work (sending e-mails, publishing
  events); running that work on request would prove nothing about the loop and would have side
  effects (extra e-mails).
- **Probes** that the new loop `health-probe` runs on its own schedule (every minute it runs the
  probes that are due) and records (status, time, duration, a machine code on failure):

  | Probe | What it does | What it catches | Every |
  | --- | --- | --- | --- |
  | `database_write` | writes (inserts or updates) the one row of `core_health_probe` and commits (5 s timeout) | a read-only database, a full disk, long locks: `SELECT 1` sees none of them | 1 min |
  | `files_write` | writes, syncs and deletes a small file in `FILES_DIR/tmp`, the same check as at startup (5 s timeout; brought by the files module) | a full disk, wrong ownership of the files directory | 1 min |
  | `email` | connects to the SMTP server, starts TLS as `SMTP_TLS` says, logs in when credentials are set, quits; no message (30 s timeout) | a revoked password, a blocked IP, a dead mail server | 1 h |

  `email` is registered by the plugin `common.email_smtp`, so an installation without e-mail
  has no such probe; the core runs whatever probes the modules and plugins hand it. A probe still
  running past its timeout (a hung disk or server) shows `TIMEOUT` and is not started again until
  that run ends, so runs never pile up.

`GET /health/detail`:

- **Key:** `Authorization: Bearer <HEALTH_TOKEN>`. Without the setting, with no header or with a
  wrong key the route answers `404`, as if it did not exist; the key is compared in constant
  time and must be at least 32 bytes (the start-up refuses a shorter one). `bootstrap.sh` and
  `install.sh` generate it once, like the other secrets.
- **Answer:** `200` when everything is fine, `503` otherwise, with the same JSON body
  (docs/API.md section 16): the database (`SELECT 1` and its latency), the migrations (the
  database's revision and the image's head), the installation marker, each loop, each probe,
  the outbox (pending events, age of the oldest). Technical fields only: no names, no addresses,
  no counts of people, no exception texts.
- **Cost:** the answer is computed at most once per 30 seconds (four short queries, cut off after
  5 seconds when the database does not answer) and served from memory in between, so an uptime monitor may poll every minute; probes are never run by a
  request.
- `/health/ready` stays as it is (no key, the database only) for Docker and `deploy.sh --wait`.

**Docker health checks, now rarer** (owner, 2026-12-04): every 2 minutes instead of 30 seconds
for the backend and the database, since Docker restarts nothing on `unhealthy` and the uptime
monitor watches from outside. The start periods grow to 120 seconds (the backend from 60, the
database from 30, enough for a crash recovery), so a slow
start is still checked every 2 seconds and is seen healthy well within `deploy.sh`'s 180-second
`--wait`. A release that is not ready within those 120 seconds is next checked only after
another 2 minutes, past the wait, so its deploy fails and rolls back; until H6 moves the
migration out of the start-up, a migration longer than about 100 seconds would hit this.

### H5. The installation marker before the migrations

Today `entrypoint.sh` migrates first and checks the marker afterwards, so a backend started on the
database of another installation (a wrong `DATABASE_URL`, a backup restored into the wrong place)
first migrates that database, then refuses. The owner decided on 2026-11-20, while planning the
backups (R6, docs/BACKLOG.md B-3), that the marker is checked before the migrations.

- A new start-up step `python -m src.core.startup migrate` first **checks the marker without
  writing anything**: every rule of docs/DEPLOYMENT.md "The installation marker" (a valid
  `INSTANCE_ID`, the files marker of another installation, the database of another installation,
  demo against real data, a missing files marker next to files), in the same order as the full
  check. It reads with plain SQL, not the model: a database not migrated yet may lack the newest
  columns. A table or a row that does not exist yet (a new database, or one from before migration
  030) passes: it is migrated and claimed afterwards.
- Then it migrates; then `python -m src.core.instance` runs the full check (with the files
  directory) and claims a new database, as before.
- The rules are the same functions as the full check, so the two cannot disagree.

### H6. Safe migrations and clear refusals

- **Lock timeout:** every migration runs with `lock_timeout` = `MIGRATION_LOCK_TIMEOUT_SECONDS`
  (default 10, passed by the start-up step). A migration that would wait for a lock held by the
  running app fails instead of queueing every request behind it; it can be retried at a quieter
  time. All migrations of one run are one transaction, so a failure changes nothing. The timeout
  limits only the wait: a long change on a busy table still blocks the app until it commits, so
  such a migration is split (expand, fill in batches, contract).
- **Exit codes** of `python -m src.core.startup migrate` and `python -m src.core.instance`, and so
  of `entrypoint.sh` (`set -e` passes them on):

  | Code | Meaning |
  | --- | --- |
  | 0 | done |
  | 10 | the installation marker refused this start (log `instance_check_refused` with its reason) |
  | 11 | the migrations, or the reading of the marker before them, failed (log `migrations_failed` with `step`; reason `LOCK_TIMEOUT` or `ERROR`) |
  | 12 | the database accepted no connection within 30 seconds, tried every second (log `database_unreachable`) |
  | 1 | anything unexpected, with its traceback (for example a files directory that cannot be written) |

- **The migration as its own deploy step:** `deploy.sh` starts the database, then runs
  `python -m src.core.startup migrate` in a one-off container of the new image (`docker compose
  run --rm --name aap-<env>-migrate`) with its own time limit (`MIGRATION_TIMEOUT_SECONDS` in
  `aap.conf`, default 900; `timeout -k 30`), and only then `up --wait`. While it runs, the release
  that ran before keeps serving. When it fails (any code, or the time limit), the deploy stops at
  once and says why: no new backend started, so no rollback is needed and none runs. After the
  time limit the deploy also ends the migration on the server (`pg_terminate_backend` by its
  `application_name`), so it stops holding locks. Starting the database may recreate it when a
  release changes its definition. A
  long migration no longer competes with the 180-second `--wait`; the backend's own start-up
  then finds nothing to migrate.
- Migrations therefore run while the previous release still serves, which the expand/contract
  rule (docs/DEPLOYMENT.md "Rollback") already requires: a release must keep working on the
  schema of the next one.

### R6. Backups (PR 4)

The design of docs/BACKLOG.md B-3, built as docs/DEPLOYMENT.md "Backups" describes:

- an image command `python -m src.app.backup` with `dump-options` (what the dump leaves out) and
  `check` (sanity counts and every `core_files` row against the files snapshot; JSON without
  personal data; exit 3 when incomplete), tested in CI with the schema;
- a host script `deploy/host/aap-backup.sh` with `backup`, `verify`, `restore`, `status` and
  `prune`, run by systemd timers per environment, turned on by `/opt/aap/<env>/backup.env`;
  `pg_dump`/`pg_restore` from the database image of the release and `restic` pinned by digest,
  all as bounded containers. A run tags its snapshots `run-<time>`; only complete runs are
  restored or verified. The restore itself is in the host script, not in the image as B-3
  first said: it stops and starts containers, which only the host can do; what depends on the
  schema stays in the image command;
- a restore goes into a target without data (no account, no file: what `install.sh` leaves), or
  replaces data with `--replace-data` after a safety run;
- installed by `bootstrap.sh` and `install.sh`; the installer does not ask for the storage yet
  (the operator writes `backup.env`), so "switched on by the installer by default" (E13 R6)
  waits for the storage provider of real associations.

### H7. Secrets from files (PR 5)

Today every secret reaches the backend as an environment variable, so anything that can read the
Docker API (`docker inspect`, a monitoring agent with the socket) sees them all.

- `/opt/aap/<env>/.env` stays the one place the secrets are kept (written by `bootstrap.sh` and
  `install.sh`, in the backups). Before every start `deploy.sh` writes each secret into its own
  file `/opt/aap/<env>/secrets/<NAME>` (mode 444 inside the directory of the environment, which
  only the deploy user may enter) and refuses to start when `POSTGRES_PASSWORD`, `JWT_SECRET_KEY`
  or `AUTH_HASH_SECRET` is empty.
- The deploy compose file mounts them as Compose secrets at `/run/secrets/<NAME>` and passes none
  of them as an environment variable: `JWT_SECRET_KEY`, `AUTH_HASH_SECRET`,
  `NOTIFICATIONS_HASH_SECRET`, `SMTP_PASSWORD`, `HEALTH_TOKEN`, `AI_GOOGLE_API_KEY`,
  `AI_GOOGLE_VERTEX_CREDENTIALS_B64`, and the database password as `DATABASE_PASSWORD`.
  `DATABASE_URL` carries no password any more. PostgreSQL reads its own from
  `POSTGRES_PASSWORD_FILE`.
- The backend reads `/run/secrets` (`SECRETS_DIR`) when it exists; an environment variable of the
  same name still wins, so local Docker and the tests keep working unchanged.
  `DATABASE_PASSWORD`, when set, is put into `DATABASE_URL`.
- A rollback to a release from before H7 still starts: its compose file reads the same `.env`.

### H8. The release contract (PR 5)

- A GitHub Release adds `release.json` and `SHA256SUMS` (of `install.sh`, `aap-release.tar.gz`
  and `release.json`). `release.json` (`schema: 1`): `version`, `commit`, `image` (`ref` and
  `digest` of the image the version tag points to), `requires` (Docker Engine, Docker Compose,
  architectures; the same minimums `install.sh` checks), `migrations.head` (the newest migration
  revision of the release).
- The image of a version is signed with cosign (keyless, the identity of the release workflow);
  CI, which builds every image of `main`, attests its build provenance. Both are kept in the
  registry next to the image.
- `docs/CONTRACT.md` lists what an operator's tooling may rely on across versions: the image and
  its tags, the release files, the settings and secrets, the volumes, the health routes, the
  start-up steps and their exit codes, the operator commands, the backup commands.

### H9. Operator commands (PR 6)

- One `--json` format (`schema: "operator-command/1"`, exactly one line on standard output) and
  one table of exit codes for every operator command (0 done, 1 refused, 2 invalid input, 3 an
  outside service, 4 not set up, 5 failed unexpectedly, 12 no database): docs/CONTRACT.md
  section 5. Logs of the commands go to standard error. The text output stays as it is, so
  `install.sh` keeps reading it.
- `create-chairman --email -` reads the address from standard input; `install.sh` passes it that
  way, so the address is never on a command line of the host.
- `test-mail` sends one test e-mail to every active chairman, and has no option for any other
  address (docs/API.md section 7).

## 5. Later (no reader now)

Done since: the statistics `stats/1` (docs/API.md section 17) and the edge site of a release
(docs/CONTRACT.md section 1, "The edge site"), both asked for by the operator platform.

- A read-only mode and a banner for planned work.
- A user id per installation for the files directory.
- Removing the old shared network `aap-edge` from both layout files and the scripts, and the
  empty `aap-<env>_internal` networks from the hosts, once no supported release predates H1.

## 6. Risks left

- A pinned image gets no security fixes until the pin is moved: the pins are checked before each
  release tag (docs/DEPLOYMENT.md "Versions and releases") and moved on purpose.
- A shared kernel and Docker daemon remain one failure domain for all installations of a host.

## 7. Frontend work

None: the epic changes no endpoint the client uses.

# E17. Operations readiness

- **Phase:** 2. **Status:** designed (2026-12-04); PR 1 (H1, H2) in progress. **Epic issue:**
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
4. `/health/detail` answers nothing without the key and never runs more than one database query
   per cache period (H4).
5. A refused installation marker stops the start-up with its own exit code and is not retried by
   the deploy (H6).

## 4. Tasks

| Task | What | Pull request |
| --- | --- | --- |
| H1 ([#244](https://github.com/Chemoday/apartment-association-platform/issues/244)) | One edge network per installation (`aap-edge-<env>`); the database network internal (`private`) | PR 1 |
| H2 ([#245](https://github.com/Chemoday/apartment-association-platform/issues/245)) | Fewer rights for containers; third-party images pinned by digest | PR 1 |
| H3 | Every background loop records its last successful pass | PR 2 |
| H4 | `GET /health/detail` behind `HEALTH_TOKEN`: database, migrations, marker, each loop, the outbox | PR 2 |
| H5 | The installation marker is checked before the migrations (design: docs/BACKLOG.md B-3) | PR 3 |
| H6 | A lock timeout for migrations, distinct exit codes of the start-up, the migration as its own deploy step | PR 3 |
| R6 | Backups (epic E13, R6; design B-3) | PR 4 |
| H7 | Secrets from files instead of environment variables | PR 5 |
| H8 | The release contract: `release.json`, `SHA256SUMS`, a signed image; `docs/CONTRACT.md` | PR 5 |
| H9 | Operator commands: one `--json` format and exit codes, `create-chairman --email -`, `test-mail` | PR 5 |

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

### H3-H9

Designed in detail in the contract commit of their pull requests (docs/API.md,
docs/DEPLOYMENT.md, docs/OBSERVABILITY.md). The outline:

- **H3, H4.** A registry of loop heartbeats in the app process; each loop declares its interval
  and marks every successful pass (a pass skipped because another process holds the loop's lock
  also counts). `GET /health/detail` with `Authorization: Bearer <HEALTH_TOKEN>` (unset: 404)
  returns technical fields only: version and commit, migration head of the database and of the
  image, the marker, the database, each loop (age of the last pass, its interval, `ok` or
  `stale`), the outbox (pending events, age of the oldest). Answer `200` when everything is fine,
  `503` otherwise, so an uptime monitor needs no JSON; values are cached for 30 seconds; the
  route has a per-IP limit. `/health/ready` stays as it is for Docker and `--wait`.
- **H5, H6.** When `core_instance` exists, the marker is checked before any migration; an empty
  database is migrated first and claimed afterwards. Migrations set a lock timeout
  (`MIGRATION_LOCK_TIMEOUT`, default 10 s). `entrypoint.sh` exits 10 when the marker is refused,
  11 when a migration fails, 12 when the database cannot be reached. `deploy.sh` runs the
  migration as a one-off container before `up --wait`, with its own time limit, and stops without
  a rollback loop on exit code 10.
- **H7.** Secrets are read from files (`secrets_dir`, Compose `secrets:`); the database password
  apart from the URL; `install.sh` and `update.sh` move an existing `.env`.
- **H8.** A release adds `release.json` (version, commit, image digest, required Docker and
  Compose, migration head, settings) and `SHA256SUMS`; the image is signed (cosign, keyless) with
  build provenance. `docs/CONTRACT.md` lists what an operator may rely on.
- **H9.** One `--json` format and documented exit codes for every operator command;
  `create-chairman --email -` reads the address from standard input; `test-mail` sends one test
  message to the chairman.

## 5. Later (no reader now)

- Statistics of an installation for an operator (`stats`), without personal data.
- An edge snippet per release, for hosts that run several versions at once.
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

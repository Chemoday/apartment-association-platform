# Deployment, CD & Rollback

The app runs on a single self-hosted VPS (`164.68.121.228`, Ubuntu 24.04, Docker) next to
unrelated services. HTTPS uses free `sslip.io` hostnames, which resolve to the IP embedded in the
name, so no domain had to be bought. Caddy obtains Let's Encrypt certificates for them on its own.

| Environment | URL | Deployed by |
| :--- | :--- | :--- |
| **dev** | https://dev.164-68-121-228.sslip.io:8443 | Automatically, on every push to `main` that passes CI |
| **prod** | https://164-68-121-228.sslip.io:8443 | Manually, by promoting a commit that already ran on dev |

Work goes into `main` through pull requests (AGENTS.md, section 4); a pull request can be tried
on dev before merging with the label `deploy-dev`.

> **Port 8443 is temporary.** Port `443` on the VPS is still used by an Outline VPN server. Once
> it moves, the switch to `443` is a change of `HTTPS_PORT` in `deploy/hosts/vps1.env`, a re-run
> of `bootstrap.sh` and an update of the `DEV_URL` / `PROD_URL` repository variables; the
> project's edge may then send HSTS too, as an association's site does (docs/ARCHITECTURE.md 4.8). Certificates are issued over port `80`
> (HTTP-01), so HTTPS works on either port.

## Topology

```text
                 Internet
                    │  :80 (ACME + redirect)   :8443 → later :443 (HTTPS)
          ┌─────────▼──────────┐
          │ aap-edge: Caddy    │  the only project container that binds host ports
          └───┬────────────┬───┘
 aap-edge-prod│            │aap-edge-dev   one edge network per environment (epic E17, H1)
   ┌──────────▼───┐   ┌────▼─────────┐
   │ aap-prod     │   │ aap-dev      │   one Compose project per environment
   │  backend ────┤   │  backend ────┤   (alias aap-<env>-backend on aap-edge-<env>)
   │  postgres    │   │  postgres    │   own private network (no route out) + volume, never published
   └──────────────┘   └──────────────┘
```

Each edge network holds the edge proxy and one backend, so a backend cannot reach another
environment's backend, and the database network `private` is internal (the database has no route
to the internet; the backend reaches mail servers and AI providers through its edge network). It
replaces the former network `internal` under a new name, because Compose does not change the
settings of a network that already exists; the old one stays behind empty and harmless. The edge
proxy joins the networks of its host from a layout file: `deploy/edge/networks.project.yml`
(`aap-edge-prod`, `aap-edge-dev`) here, `deploy/edge/networks.site.yml` (`aap-edge-site`) on an
association's own VPS. `deploy.sh` creates the network of its environment when it is missing and
attaches a running edge proxy to it. The old shared network `aap-edge` is kept, unused, so that a
rollback to a release from before this change still starts. Applying this change to the
project's VPS, and why a `bootstrap.sh` from before it must not run there again:
docs/epics/E17_OPERATIONS_READINESS.md, H1.

Server layout (`/opt/aap`):

| Path | Owner | Contents |
| :--- | :--- | :--- |
| `aap.conf`, `bin/ssh-gate`, `bin/aap-disk-check`, `edge/`, `host-history` | root | Installed by `bootstrap.sh`; the CI key cannot change them. `host-history` lists every run of `bootstrap.sh` |
| `dev/`, `prod/` | deploy | `.env` (secrets, mode 600), `current_sha`, `previous_sha`, `history` |
| `dev/files/`, `prod/files/` | uid 1000 (the backend) | Uploaded files (epic E11), mode 700. On a host whose first account got uid 1000 (often `deploy` itself) that account owns them too; `/opt/aap/<env>` is 750 and `deploy` is in the `docker` group anyway |
| `releases/<sha>/` | deploy | The release of the current and the previous commit of each environment; older ones are removed by `deploy/cleanup.sh`. `deploy/`: the scripts it runs with; `DEPLOY_FROM`: the commit they come from (the commit itself, or the newest commit of `main` for a pull request's head); `IMAGE_DIGEST`: the digest of its newest deploy |

Outside `/opt/aap`: the systemd units `aap-disk-check.service` and `.timer` in
`/etc/systemd/system`, and only when the host file asks for them, a swap file and
`/etc/systemd/journald.conf.d/aap.conf`.

## Pipeline

```text
pull request ──► CI: ruff + pytest (PostgreSQL service), frontend lint + test + build ──► image ghcr.io/chemoday/apartment-association-platform:<head sha>
   label deploy-dev ──► Deploy (dev, <head sha>) ──► smoke test via the public URL
push to main ──► CI: ruff + pytest ──► image :<sha> and :main ──► Deploy (dev) ──► smoke test via the public URL
manual       ──► Deploy (prod, <sha>) ──► smoke test via the public URL
tag vX.Y.Z   ──► Release: checks ──► image :<sha> also tagged :vX.Y.Z ──► GitHub Release (install.sh, aap-release.tar.gz)
```

- **`.github/workflows/ci.yml`** runs on every pull request and every push to `main`. Images are
  built once per commit and tagged with its SHA; servers never build. The image contains the
  client: its first stage builds `frontend/` with bun (an empty `frontend/` gives an API-only
  image).
- **Pull request preview.** A same-repository pull request with the label `deploy-dev` is deployed
  to dev after CI, on every push to it: its image, with the deploy scripts of `main` (below). The Frontend sync pull request carries the label, so each
  frontend version shows up on dev before the merge (docs/FRONTEND_GIT_WORKFLOW.md). Dev shows
  whatever was deployed last; the next merge to `main` replaces a preview. Do not preview a pull
  request that changes database migrations.
- **`.github/workflows/release.yml`** runs only on a pushed tag `v*` and deploys nothing: it tags
  the image CI already built and publishes the release that associations install from (section
  "Versions and releases (R5b)"). A tag push starts no CI run and no deploy, and the job holds no
  deploy key: only the workflow's own token, with `contents: write` and `packages: write`.
  Versions are tagged only on the owner's request.
- **`.github/workflows/deploy.yml`** is reused by CI for dev and is the manual entry point for prod
  and rollbacks: *Actions → Deploy → Run workflow*, pick `prod`, paste the full commit SHA.
  The `production` environment only accepts runs from `main`.
- The job connects as `deploy@164.68.121.228`. That key is pinned to a forced command
  (`deploy/ssh-gate.sh`), so all it can run is `deploy <dev|prod> <sha> <image digest>` or
  `status`. It cannot get a shell or set up port forwarding.
- **The image runs by its digest.** CI passes the digest it built; a manual run without one
  (`image_digest` left empty) takes the digest of the commit's image. Every deploy except the
  preview of a pull request requires CI's provenance attestation of that digest, made on `main`
  for that commit (`gh attestation verify ... --source-digest <sha> --source-ref
  refs/heads/main`), so neither a moved tag nor a digest typed by hand brings another image. The
  gate writes the digest into `/opt/aap/releases/<sha>/IMAGE_DIGEST`, and `deploy.sh` runs
  `ghcr.io/<repo>@<digest>` and records it in the environment's `history` (`<time> <sha>
  <digest>`). An automatic rollback and the backups run the digest the environment's own history
  names for the commit.
- The gate accepts a commit for **dev** when it is on `main` or is the head of an open same-repo
  pull request. It accepts a commit for **prod** only when it is on `main`, is listed in dev's
  history, and has the digest dev ran (prod runs the very bytes dev ran; a history line from
  before the digest was recorded promotes without that comparison).
- **What runs on the host always comes from `main`.** A commit of `main` runs with its own
  `deploy/` (downloaded once into `releases/<sha>/`); the head of a pull request brings only its
  image and runs with `deploy/` of the newest commit of `main`, downloaded again for each deploy.
  `releases/<sha>/DEPLOY_FROM` names the commit whose `deploy/` is there, and a directory without
  it is downloaded again. So a change of `deploy/` (the compose file, `deploy.sh`, the settings of
  an environment) is never tried by a preview: it runs on dev after the merge. A re-run of a CI
  run from before this rule sends `deploy <env> <sha>` without the digest and is refused; a new
  push to the pull request runs the workflow of its merge with `main` and sends it.
- **One key for both environments.** The CI key and the host user `deploy` serve dev and prod
  alike. A separate key and host user for prod, held only by the `production` environment, would
  separate them further (an open decision of the owner).
- The short-lived `GITHUB_TOKEN` used to pull the image goes over stdin into a throwaway Docker
  config and is never written to the server.

## Demo mode and the installation marker

Whether an environment is a demo is its own setting (epic E13, task R1), not something fixed in
the deploy files. The settings of each environment on the project's VPS live in
`deploy/environments/<env>.env`: in the repository, no secrets. `deploy.sh` reads the file of the
release it deploys and exports its values, and `deploy/docker-compose.deploy.yml` passes them to
the backend. Secrets stay in `/opt/aap/<env>/.env`.

| Variable | Compose default | dev | prod | Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `DEMO_MODE_ENABLED` | `false` | `true` | `true` | Anyone can act as anyone (`X-Demo-User-Id`) |
| `SEED_DEMO_DATA` | `false` | `true` | `true` | The demo building into an empty database |
| `FILES_IN_DEMO` | `false` | `true` | `false` | Uploads in demo mode (section "Uploaded files") |
| `ENABLED_PLUGINS` | `common.csv_export` | `common.csv_export,countries.ee.building_registry` | `common.csv_export` | Plugins of the environment |
| `INSTANCE_ID` | none, required | `project-dev` | `project-prod` | Which installation the data belong to (below) |

- **The deploy compose file defaults to a real installation:** without its settings an
  environment runs without demo mode and without the seed. The local `docker-compose.yml` stays a
  demo out of the box (`INSTANCE_ID` `local`).
- **`ENVIRONMENT`** is the name of the environment (`dev`, `prod`), set by `deploy.sh`. A demo on
  an association's own VPS (the installer of task R5a) runs as `prod`, like the public demo on
  prod: uploads (`FILES_IN_DEMO`) and sign-in mail in demo mode (`AUTH_MAIL_IN_DEMO`) are allowed
  only for `ENVIRONMENT` local, dev or test, so in such a demo they stay off.
- **The seed:** at startup, after the migrations and the marker check, `entrypoint.sh` runs
  `python -m src.app.seed`. It seeds the demo building into an **empty** database once and does
  nothing on every later start, when the database already has a building, or when the marker says
  the database belongs to a real installation. To start the demo over on dev, the dev database
  has to be emptied; prod is never reset by a deploy.

### The installation marker

Every installation has an `INSTANCE_ID` (3 to 64 characters: lowercase letters, digits and
`-`, starting with a letter or a digit; not a secret). Its database and its files directory carry
it (docs/BACKLOG.md B-4): the table `core_instance` (docs/SCHEMA.md section 6) and the file
`FILES_DIR/INSTANCE`. The start-up checks it twice (epic E17 H5). **Before the migrations**,
`python -m src.core.startup migrate` applies every rule below, reading only (plain SQL, since
the schema may be older than the image): the database or files of another installation are
never migrated. **After the migrations**, `python -m src.core.instance` runs the rules again
under an advisory lock and claims a new database (a database without a marker passes the first
check and is claimed here):

1. refuses to start without a valid `INSTANCE_ID`;
2. on a database without a marker (a new installation, or one from before task R1) writes the
   marker with this `INSTANCE_ID` and with `demo` = `DEMO_MODE_ENABLED` or `SEED_DEMO_DATA`, and
   writes `FILES_DIR/INSTANCE`, unless that file names another installation. A database from
   before the marker is claimed even when it has files and the directory has no `INSTANCE` yet
   (dev and prod on their first start after R1); rule 5 applies from then on;
3. on a database with a marker refuses to start when the marker names another installation, or
   when demo mode is on and the marker says the database belongs to a real installation (anyone
   could act as its chairman);
4. refuses to start with demo mode off on demo data (the marker says `demo`, or this first start
   would write it so because of the seed) unless `ENVIRONMENT` is local, dev or test: a real
   association never starts on the fictitious people of a demo, and a demo database never
   becomes a real one. Locally and on dev it is allowed (a test of the e-mails with the seeded
   building) and logged as a warning;
5. refuses to start when `FILES_DIR/INSTANCE` names another installation or cannot be read, or is
   missing while the database has files (the files directory of another installation, or an
   empty one); a missing file next to a database without files is written.

Nothing is written unless every rule passes. When several fail, the reason reported is the
first in this order: rule 1, a files marker of another installation (rule 5), rule 3, a missing
files marker (rule 5), then rule 4.

A refusal ends the start-up with exit code 10 and one log line `instance_check_refused` and a
reason code
(`INSTANCE_ID_MISSING`, `INSTANCE_ID_INVALID`, `DATABASE_OF_ANOTHER_INSTANCE`,
`DEMO_ON_REAL_DATA`, `REAL_ON_DEMO_DATA`, `FILES_OF_ANOTHER_INSTANCE`, `FILES_MARKER_MISSING`)
and, for a mismatch, the installation id found (only when it is a valid id), never with other
data. `deploy.sh` meets it in its migration step, before the new release starts: it stops and
leaves the running release as it is.

Exit codes of the start-up steps (`src/core/exit_codes.py`; `entrypoint.sh` passes them on;
epic E17 H6): `0` done, `10` the marker refused the start, `11` the migrations, or the reading of
the marker before them, failed (log `migrations_failed` with `step` and the reason
`LOCK_TIMEOUT` or `ERROR`), `12` the database accepted no connection within 30 seconds (log
`database_unreachable`; tried every second, because on a first install the database may report
healthy before it takes network connections). Any other error ends the step with code 1 and its
traceback. A migration waits at most `MIGRATION_LOCK_TIMEOUT_SECONDS` (default 10) for a lock
held by the running app, then fails; all migrations of one run are one transaction, so a failure
changes nothing. The timeout limits only the wait: locks a migration has taken are held until it
commits, so a long change on a busy table still blocks the app meanwhile; split such a migration
(expand, fill in batches, contract).
`python -m src.core.instance show` prints the marker as JSON (`instance_id`, `demo`,
`created_at`, `files_instance_id`), for the installer and for a look by hand, on a migrated
database (in the running container: `docker compose exec backend python -m src.core.instance
show`). The first three are `null` before the first start; `files_instance_id` is `null` without
the file and `""` when the file holds no valid id. Moving data on
purpose (a prod copy into dev) has no command yet (B-4, point 3).

## Resource limits and disk hygiene

Several instances and unrelated services share the host, so nothing may grow without a bound
(docs/BACKLOG.md B-11, B-12; docs/epics/E11_FILE_STORAGE.md, sections 7-8).

| What | Where | Limit |
| :--- | :--- | :--- |
| Request bodies | `deploy/edge/site.caddy`, and the same table in the backend (`src/core/body_limit.py`, JSON `413 REQUEST_TOO_LARGE` where the backend is reached directly) | 1 MB (decimal) for every route; 4 MB for `POST /api/v1/issues/{id}/photos`; 20 MB for `POST /api/v1/documents`; 8 MB for `POST /api/v1/setup/csv`, `.../check` and `.../apply` (the setup wizard, E13 R7), which, like the bulk invitations, refuses a body unread without a signed access token; 2 MB for the bulk invitations (`POST /api/v1/auth/invitations/bulk` and `.../bulk/preview`); the backend never receives more than the limit, and the client gets a bare 413 (docs/API.md, section 0). The backend refuses a larger body itself (`REQUEST_TOO_LARGE`) on every route but the uploads, which check their own `Content-Length` before reading (E11) |
| Slow clients | `deploy/edge/Caddyfile` | 10 s for the headers, 3 min for a body, 2 min idle |
| Slow backend | `deploy/edge/site.caddy`, every `reverse_proxy` | 5 s to connect to the backend, 2 min for its answer to start once the request is sent |
| Requests at once | `entrypoint.sh` | uvicorn `--limit-concurrency` (`UVICORN_LIMIT_CONCURRENCY`, default 200, connections and requests together): past it a new request gets a bare `503` at once instead of queueing; below it a request waits at most 10 s for a database connection (`503 SERVICE_BUSY` after that, docs/API.md section 0) |
| Database connections of the app | `src/core/database.py` (`APP_CONNECTION_LIMITS`) | `statement_timeout` 60 s, `lock_timeout` 30 s, `idle_in_transaction_session_timeout` 5 min, and at most 10 s of waiting for a pooled connection; a request cut off by them answers `503 SERVICE_BUSY`. The operator commands (`python -m src.core.cli`) use the same engine and limits; the start-up steps (migrations, the marker, the demo seed) and the backup check use engines without them |
| HTTPS only | `install/Caddyfile` (an association's own VPS only: the project's edge serves HTTPS on 8443, where HSTS would send browsers to 443) | `Strict-Transport-Security: max-age=31536000` (one year, no subdomains); the backend adds `X-Frame-Options: SAMEORIGIN`, a `Content-Security-Policy` that lets the client load only from its own origin (with `frame-ancestors 'self'`; the full policy in docs/ARCHITECTURE.md 4.8) and `X-Content-Type-Options: nosniff` |
| Client address | `entrypoint.sh`, `deploy/docker-compose.deploy.yml` | uvicorn trusts `X-Forwarded-For` only from `FORWARDED_ALLOW_IPS` (default `127.0.0.1`); the deployed compose sets `*` because the backend's edge network holds only the edge proxy and that one backend (topology above) |
| Container rights | both compose files | the backend drops every capability; the backend, the database and the edge proxy set `no-new-privileges`; the edge proxy keeps only `NET_BIND_SERVICE` (to bind ports 80 and 443) |
| Third-party images | `deploy/docker-compose.deploy.yml` (`postgres`), `deploy/edge/docker-compose.yml` (`caddy`), the `Dockerfile` (`python`, `oven/bun`), and every action of `.github/workflows/` (by commit SHA, the tag in a comment; `git ls-remote --tags https://github.com/<owner>/<action> <tag>` gives it, `<tag>^{}` for an annotated tag) | pinned by digest; `bootstrap.sh` and `install.sh` read the Caddy image from the edge compose file. To move a pin: `docker buildx imagetools inspect postgres:16-alpine` (or `caddy:<version>-alpine`), put the new `sha256:` after the tag, and deploy to dev first: a new database image restarts the database of every environment once |
| Backend | `deploy/docker-compose.deploy.yml` | 512 MB of memory, 2 CPUs, 200 processes; read-only root filesystem with a 64 MB `/tmp` |
| Database | `deploy/docker-compose.deploy.yml` | 384 MB of memory, 200 processes; `max_wal_size=256MB`, `temp_file_limit=512MB` |
| Edge proxy | `deploy/edge/docker-compose.yml` | 256 MB of memory, 200 processes |
| Container logs | both compose files | 3 files of 10 MB per container |
| Health checks | `deploy/docker-compose.deploy.yml`, `docker-compose.yml` | deployed: every 2 min once started (epic E17 H4: Docker restarts nothing on `unhealthy`, and the uptime monitor watches from outside through `/health/detail`, below), fast only while starting (`start_interval`: backend 2 s, database 1 s, both within a 120 s start period); local `docker-compose.yml`: every 30 s (an engine older than 25 ignores `start_interval` there); unhealthy after 3 failures; the backend check is `python -S -I /app/src/core/healthcheck.py`, a plain socket request to `/health/ready` without site packages or `urllib` (below) |
| Images and releases | `deploy/cleanup.sh`, run by `deploy.sh` after a healthy deploy | only the current and the previous release of each environment are kept; images of other services are never touched |
| Disk | `aap-disk-check.timer` (hourly) | a warning in the journal (tag `aap-disk-check`) and a failed unit at 70% and 85% of `DISK_BUDGET_GB`, or below 20% free on the host; image sizes are summed per image, so the estimate errs on the high side |

- **Why the health checks are rare** (measured on dev with cgroup CPU counters, 2026-11-19,
  issue [#166](https://github.com/Chemoday/apartment-association-platform/issues/166)): every
  check is a process started in the container (`docker exec` alone costs about 160 ms of CPU).
  The old backend check (`python -c` with `urllib.request`, every 5 s) cost about 570 ms per run,
  so an idle backend used about 12 % of a core while the application itself used under 1 %; the
  database's `pg_isready` every 3 s cost about 5 % more. That limits a 1 vCPU VPS and how many
  installations share a host. The new backend check costs about 390 ms per run against 810 ms
  for the old one (measured side by side in the same container, before the image held compiled
  standard library modules), and runs 6 times less often. Since the same change the image holds
  the bytecode of the standard library and of the application (`compileall` in the Dockerfile):
  the base image ships none, and the container can never write it, so every check and every
  `python -m` step of `entrypoint.sh` recompiled the modules it imports.

  | Idle dev, 5 min, share of one core | Backend | Database |
  | :--- | :--- | :--- |
  | Before (checks every 5 s and 3 s) | 13.2 % | 5.1 % |
  | After (every 30 s, the new backend check, compiled modules) | 1.1 % | 1.1 % |

  With the compiled modules a check costs 162 ms of CPU, of which 117 ms is `docker exec`
  itself (the old check would cost 319 ms in the same image). An idle installation now uses about
  2 % of a core instead of about 18 %. Every 2 minutes instead of 30 seconds (E17 H4)
  divides the cost of the checks by four once more: about 0.3 % of a core for both checks of an
  installation, so 30 installations on one host spend about a tenth of a core on them.

  `start_interval` needs Docker Engine 25 or newer and Docker Compose 2.20.2 or newer. A recent
  Compose on an older engine fails on it; an older Compose rejects the key. So
  `install/install.sh` refuses both with a message, and `deploy/bootstrap.sh` refuses an older
  engine. An older Compose on an older engine (for example engine 24 with Compose 2.21 on a
  developer's machine) ignores `start_interval`: `docker compose up` still works, the services
  only turn healthy about 30 s later each.
- The limits of the app containers arrive with a deploy (they are part of the release), the
  uvicorn and database limits above included; the edge limits (`site.caddy`, its body limits and
  timeouts), the disk check and the host-wide settings arrive with `bootstrap.sh` on the project's
  host, and with `install.sh` / `update.sh` of a release on an association's own VPS.
- **A live release is never removed.** `deploy/releases.sh` holds the one rule every script that
  removes release directories or images follows (`cleanup.sh`, `bootstrap.sh`): the current and
  the previous release of each environment, every release whose directory changed in the last
  two hours (`ssh-gate.sh` places or touches it before the deploy starts), and the release a
  container of the host was started from, are live. The environments are those `ENVIRONMENTS`
  names and every other directory of `/opt/aap` that holds deploy state, so a wrong list hides
  none. The rule is asked right before each removal, never once ahead; when the state of an
  environment cannot be read (an empty or broken `current_sha` or `previous_sha`, or a history
  without a `current_sha`), nothing is removed at all; links under `releases/` are never
  followed. `deploy.sh` replaces the state files by renaming, and
  `ssh-gate.sh` and `install.sh` replace a release directory by moving the old one aside first.
  `tests/ops/test_deletions.py` lists every deletion of the host scripts with the reason it is
  safe; a new one fails the tests until it is reviewed.
- A deploy, and `ssh-gate.sh` while it places a release, hold a shared lock on
  `/opt/aap/releases/.deploy.lock`; the clean-up runs only when it gets the exclusive lock at
  once, and `bootstrap.sh` waits for it before it changes a release.
- Images of an earlier repository name are removed only when the host file lists them in
  `REMOVE_IMAGES_OF` (a rollback to a commit before the rename needs them): plain names only (no
  pattern, tag or digest, which `docker image ls` would widen), never the host's own image, and
  each listed tag is checked again.
- A rollback to a release placed before task 011 (2026-12) runs that release's own `deploy.sh`
  and `cleanup.sh`, which follow the older rules (the image by its tag, the live set computed
  once); such releases age out with the next two deploys of each environment.
- Where a disk warning goes beyond the journal is open (B-11). Check it with
  `systemctl --failed` or `journalctl -t aap-disk-check`.

## Health of each part (`/health/detail`, epic E17)

`/health/ready` says only that the database answers. `GET /health/detail` (docs/API.md section 16)
says which part of an installation is broken: the database, its migrations, the installation
marker, each background loop (its last successful pass), the outbox, and probes that really run
on their own schedule in the loop `health-probe`: a write to the database every minute, a write
to the files directory every minute and, with e-mail on, a login to the SMTP server every hour
(no message). It answers `200` or `503` and needs a key, so it may face the internet.

- **The key** `HEALTH_TOKEN` is a secret of each environment, generated once by `bootstrap.sh`
  (project's VPS) and `install.sh` (an association's VPS) into `/opt/aap/<env>/.env`, at least
  32 bytes; without it the route answers `404`. To read it on the host:
  `sudo sed -n 's/^HEALTH_TOKEN=//p' /opt/aap/<env>/.env` (never paste it anywhere public).
- **An uptime monitor** (for example Uptime Kuma, outside the host): a monitor of type HTTP(s)
  on `https://<site>/health/detail`, with the header `Authorization: Bearer <key>`, accepted
  status `200`, every 60 seconds or more. The answer is computed at most once per 30 seconds, so
  polling costs nothing; a `503` means one of the parts failed, and the JSON says which.
- **Without e-mail** (the project's VPS) there is no `email` probe; an installation whose mail
  server refuses the login shows `email` `failing` with `SMTP_AUTH_FAILED` within an hour, long
  before a resident misses a sign-in link.

## Read-only mode and the maintenance notice (backend task 003)

Before a restore, a move to another server or a long migration, switch the site to read-only
instead of stopping it: people keep reading, and every change is refused with a notice. Ahead of
planned work, set a notice that the app shows to everyone until the work ends. Both are operator
commands (docs/CONTRACT.md section 8), survive a restart, and never come back with a restore:

```bash
docker exec aap-<env>-backend-1 python -m src.core.operating read-only-on
docker exec aap-<env>-backend-1 python -m src.core.operating maintenance-set \
    --starts-at 2027-01-05T00:00:00Z --ends-at 2027-01-05T03:00:00Z
docker exec aap-<env>-backend-1 python -m src.core.operating status
```

While read-only, no e-mail goes out but sign-in links; mail waiting in the queue goes after
`read-only-off`. A switch returns once the running backend applies it (exit code 3 if it does not
within 10 s).

## Uploaded files

Files of epic E11 live on the host, never in the image or the database (docs/ARCHITECTURE.md
section 10): `/opt/aap/<env>/files` (created by `bootstrap.sh`, owned by uid 1000, mode 700) is
mounted at `/data/files` in the backend (`FILES_DIR`). Settings, all in the environment:

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `FILES_DIR` | `var/files` (`/data/files` in both compose files) | Root of `blobs/` and `tmp/` |
| `FILES_QUOTA_MB` | 2048 | Quota per association (E11 section 6: about 0.5 GB + 25 MB per apartment) |
| `FILES_USER_MB_PER_DAY` | 20 | Stored bytes per user and day |
| `FILES_MIN_FREE_MB` | 5120 | Uploads stop below this free space on the disk of `FILES_DIR` |
| `FILES_IN_DEMO` | `false` | Uploads in demo mode; only for `ENVIRONMENT` local, dev or test. `true` for dev and `false` for prod (`deploy/environments/<env>.env`) |
| `FILES_DEMO_QUOTA_MB`, `FILES_DEMO_RETENTION_HOURS` | 100, 24 | The quota and the retention while in demo mode |
| `FILES_JANITOR_ENABLED` | `true` | The hourly clean-up loop |
| `REGISTRY_CALLS_PER_DAY` | 10 | Calls to the public building register per installation and UTC day (epic E12, S-10) |
| `REGISTRY_WATCH_ENABLED` | `true` | The loop that reminds the board of an expiring energy certificate, every 6 hours |
| `CHAT_PURGE_ENABLED` | `true` | The building chat's loop that deletes messages older than 2 hours, every minute |

The files are in the backups (section "Backups"): every 6 hours, only new blobs.

## AI providers (epic E15)

The translation of user content (docs/API.md section 15) and later capabilities of the AI layer
(docs/ARCHITECTURE.md sections 16-18) need an AI provider. Without one the features stay off and
the client hides them; no key is needed for anything else. The operator (the association itself,
or whoever hosts it) brings the provider account and pays for it.

- **Enable** one provider plugin in `ENABLED_PLUGINS` (one at a time; two fail at start-up):
  - `common.ai_google`, one of three ways (anything else stops the start):
    1. the Gemini API with a key from Google AI Studio: `AI_GOOGLE_API_KEY` alone (secret, in
       `.env`);
    2. Vertex AI with an API key bound to a service account (Vertex AI express mode, a key that
       starts with `AQ.`): `AI_GOOGLE_API_KEY`, `AI_GOOGLE_VERTEX_PROJECT` (the key's project id)
       and `AI_GOOGLE_VERTEX_LOCATION`;
    3. Vertex AI with a service account's own key: `AI_GOOGLE_VERTEX_PROJECT`,
       `AI_GOOGLE_VERTEX_LOCATION` and `AI_GOOGLE_VERTEX_CREDENTIALS_B64` (secret: the JSON key,
       base64-encoded: one line in `.env`, which `deploy.sh` hands to the container as a secret
       file like the others, epic E17 H7).
  - **The location** is `global` or a region such as `europe-west4`. Measured on 2026-11-30 with
    an express mode key: `gemini-3.1-flash-lite` and `gemini-3.5-flash-lite` answered only on
    `global` (every EU region answered `404`), and the 2.x models were no longer offered. On
    `global` Google picks where a request is processed, so a pinned EU region needs a model the
    region offers; check the region's model list before choosing it.
  - `common.ai_gateway` (task T3): `AI_GATEWAY_URL` and `AI_GATEWAY_TOKEN` (secret), for a gateway
    that holds the key for several installations on one server.
- **Then the chairman** turns on `translation.enabled` in the app (docs/API.md section 9).
- **On the project's dev environment** the translation runs on Vertex AI with an API key:
  `common.ai_google` in `deploy/environments/dev.env`; the account in `/opt/aap/dev/.env`
  (`AI_GOOGLE_API_KEY`, `AI_GOOGLE_VERTEX_PROJECT`, `AI_GOOGLE_VERTEX_LOCATION=global`). Prod has
  no AI provider.
- **Limit the account, not only the app.** Use a provider project for this alone, with paid terms
  (no training on the data) and a budget alert. A budget does not stop spending, so also lower the
  project's requests-per-minute quota for the model: that is the hard ceiling. Restrict an AI
  Studio key to the server's IP address and to the one API, and an express mode key to the
  Vertex AI API. With Vertex AI, give the service
  account only the role to call models.
- **The app's own limits** (defaults in `src/core/config.py`): `AI_TRANSLATION_ENABLED` (`true`,
  the server's switch), `AI_TRANSLATION_MODEL` (`gemini-3.5-flash-lite`),
  `AI_TRANSLATION_MAX_CHARS` (12 000 per request), `AI_TRANSLATION_USER_CALLS_PER_HOUR` (30),
  `AI_TRANSLATION_USER_CHARS_PER_DAY` (20 000), `AI_TRANSLATION_CHARS_PER_MONTH` (`0` = no
  monthly limit, the default for an association that pays its own key; a hosting sets it per
  package; the month's usage is counted either way, about 6 000 characters in a building of 60
  apartments by an estimate), `AI_TRANSLATION_CACHE_DAYS` (30),
  `AI_MAX_CONCURRENT_CALLS` (4), `AI_TIMEOUT_SECONDS` (20).
  `deploy/docker-compose.deploy.yml` passes the provider settings, `AI_TRANSLATION_ENABLED`,
  `AI_TRANSLATION_MODEL` and `AI_TRANSLATION_CHARS_PER_MONTH` from the environment's files; the
  other limits keep their defaults.
- **Rotating a key:** put the new one into `.env`, run `install/update.sh` (or the deploy) to
  restart, then delete the old key at the provider.
- **Privacy:** the association is the controller and the provider a processor; the chairman's
  settings screen says that texts are sent to the provider. Only the translatable fields are
  sent, with e-mail addresses, phone numbers, IBANs, personal codes and links masked; never the
  author, the apartment or a user id. A name or an address written in the text itself is sent, and
  so is a contact in an unusual spelling. Neither texts nor answers are logged.

## Backups (epic E13 R6)

Design and reasons: docs/BACKLOG.md B-3. Per environment, separately: the database, the files
and the secrets, into one encrypted `restic` repository **per environment** (never shared: a
restore picks the newest run of its own host name) outside the VPS, at a provider other than the
VPS's. Nothing of it runs inside the web application, and its keys never enter the application's
environment. The script is `deploy/host/aap-backup.sh`.

**Turned on per environment** by a root-only file `/opt/aap/<env>/backup.env` (mode 600,
`KEY=VALUE` without quotes; never in the repository; a copy in the operator's password manager):

| Variable | What |
| :--- | :--- |
| `RESTIC_REPOSITORY` | the repository, for example `s3:https://<endpoint>/<bucket>/<installation>` |
| `RESTIC_PASSWORD` | its password: without it the backup cannot be read |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | the storage key of this host (an S3 API key; for Google Cloud Storage an HMAC key of a service account with *Storage Object Admin* and *Storage Legacy Bucket Reader* on the bucket only) |
| `BACKUP_PING_URL` | optional: a dead-man's switch (for example Healthchecks), pinged after each scheduled run and with `/fail` after a failed one; given to `curl` on standard input, never on a command line |

**A storage key that cannot delete the backups.** The best key for the host may add objects and
delete only those under `<repository>/locks/`; with it everything but `prune` works. A key that may
delete nothing at all works too, with two limits, because restic cannot remove its lock files:

- each of the three steps of a `backup` (database, files, settings) must finish within about 20
  minutes: restic then fails to renew its lock and cancels the step. The first backup of many
  photos over a slow line can take longer: make it with a key that may delete the locks;
- every `backup` (and the safety run of a `restore`) leaves its lock files. Commands that only read
  take no lock (`--no-lock`), so `verify` passes beside them, but they slow every command down and
  `prune` refuses while any is there.

Such a key protects the backups only where adding cannot replace an object either: turn on the
versioning of the bucket (docs/BACKLOG.md B-3).

**Pruning with a key that may delete** (see "Kept and pruned" below): with locks left behind, wait
until 30 minutes after the last backup, run `restic unlock` (it removes only stale locks),
then `prune`. Never `unlock --remove-all` while a backup runs. On one host `prune` waits for a
running `backup`, `verify` or `restore`, but not for an `export` or `inspect`; on another machine
it is refused beside a running `backup` and waits for nothing else. A command whose run is pruned
meanwhile fails: `verify`, `export` and `inspect` are simply run again, a `restore` may by then
have emptied the target, so never prune during one.

Without the file nothing is backed up. `bootstrap.sh` and `install.sh` install the script and the
timers, and enable the timers of an environment that has the file when they run; after writing
`backup.env` for the first time, run them again (or `systemctl enable --now
aap-backup@<env>.timer aap-backup-verify@<env>.timer`).

**The commands** (`/opt/aap/bin/aap-backup <env> <command>`, as root):

| Command | What it does | Exit codes |
| :--- | :--- | :--- |
| `backup` | one run, tagged `run-<UTC time>`: (1) the database: `pg_dump -Fc -Z0` of the database image with the options the release gives (`python -m src.app.backup dump-options`: the chat messages are left out; no options, no dump), straight into `restic`; (2) the files: `files/blobs` and `files/INSTANCE`; (3) last, the secrets and settings: `.env` and `settings.env`. A run with all three is **complete**; a run cut off half-way is never used by `verify` or `restore`. Once a night also a compressed dump in `/opt/aap/<env>/backups`, kept 7 days | 0 done, 1 failed |
| `verify` | restores the database of the newest complete run into a throwaway PostgreSQL on an internal network, runs `python -m src.app.backup check` of the release on it (counts of the main tables, and every file row not deleted against the files of the same run), then `restic check --read-data-subset=5%` | 0 done, 1 failed, 3 the backup is incomplete (a file without its blob, or no building), 5 the repository cannot be read, 6 no complete run yet |
| `restore [--replace-data] [--app-secrets-only] [--from <env>] [<run>]` | the newest complete run that is not a safety run, or the run named (`status` lists them, safety runs too); `--from` reads the runs of another environment of the same repository (moving data between environment names, or a test restore). Into a target **without data**: no user account and no stored file, which is what `install.sh` leaves on a new server (it creates the building and invites the chairman; nobody has signed up). A target with data is refused with exit 4, unless `--replace-data` is given: then a safety run of the target (tags `pre-restore-db`, `-files`, `-config`) comes first, so the replaced data come back with `restore --replace-data <that run>`. It stops the backend, empties the database (`DROP SCHEMA public`), restores the database and the files into place, merges the backup's `.env` into the target's (the backup's keys win, keys only the target has stay, the database password stays the target's, since its database was created with it), takes the `INSTANCE_ID` from the restored `files/INSTANCE` into `settings.env` (the host name and IP stay this server's), then deploys the current release. Sessions, sign-in links and invitations of the backup keep working. With `--app-secrets-only` (what `install.sh --restore` passes) only `JWT_SECRET_KEY`, `AUTH_HASH_SECRET` and `NOTIFICATIONS_HASH_SECRET` of the backup are taken, the secrets the data depend on; every other key stays the target's | 0 done, 1 failed, 2 usage, 4 the target holds data, 5 the repository cannot be read, 6 no complete run (or not the named one) |
| `inspect [--from <env>] [<run>]` | reads, changes nothing: one JSON line `{"schema": "backup-inspect/1", "run", "migrations_head", "country"}` of the run that `restore` would take; the migration from the dump (`pg_restore` of the release's database image, `null` without one), the country from its `settings.env` (`null` without). Needs no running environment: `install.sh --restore` asks it before it installs anything | 0, 1 failed, or the newest run is not certain: name it, 2 usage, 5, 6 |
| `export --to <dir> --password-file <file> [--json] [<run>]` | a clean copy of one run for its owner, when an association leaves a hosting (task 016 of the operator): a **new** restic repository in `<dir>` (must not exist or be empty) with a new password written to `<file>` (created with mode 600, refused if it exists; never printed), holding the database, the files and a config of only the three secrets above plus the plain setting `COUNTRY`. Its snapshots carry the host name `aap-site`, so `install.sh --restore` reads them without `--from`. It only reads this environment's repository (the host's storage key is enough) and needs neither the stack nor the database. Checks the free space first (the database and twice the files, which pass through a temporary folder next to `<dir>`). With `--json` one line `{"schema": "backup-export/1", "run", "repository", "snapshots": {"db", "files", "config"}, "sizes": {"db_bytes", "files_bytes", "total_bytes"}, "carried": {"env": [names], "settings": [names]}, "migrations_head"}`, the logs on standard error. A failure removes what it made | 0, 1 failed, 2 usage, 5, 6, 7 `<dir>` or `<file>` exists, 8 not enough free space |
| `status` | as JSON: the number of runs, the newest complete one, and the last 30 complete runs, marked as safety runs or not, with the size of their database dump and files (docs/CONTRACT.md section 6) | 0, 5 when the repository cannot be read |
| `prune` | forgets the runs that never completed and are older than a day, and the complete runs the retention below keeps no longer, then `restic prune`. The retention is reckoned by whole runs, at the time of the run's tag (UTC): the three snapshots of a run are kept or forgotten together, even when they were written on both sides of midnight | 0 done, 1 failed, 5 the repository cannot be read |

Each step logs one line to the journal (tag `aap-backup`): the step and the run, never data.
Every tool container is bounded (1 CPU, 1 GB of memory, 200 processes), and one run at a time
holds a lock for the whole host, so dev and prod never dump together; a scheduled run waits its
turn up to 3 hours (`verify` up to 1 hour). The host needs Docker, `python3`, `curl`, `flock` and `runuser`; `pg_dump`,
`pg_restore` and `psql` come from the database image of the release (its version matches the
server), `restic` from `restic/restic` pinned by digest in the script.

**When:** `aap-backup@<env>.timer` runs `backup` every 6 hours (at most 6 hours lost) and
`aap-backup-verify@<env>.timer` runs `verify` once a day (B-3 asked for monthly; daily costs
little and catches a broken backup within a day). A run that hangs is stopped after 6 hours
(verify: 3).

**Kept and pruned:** every run of the 7 days before the newest one, then the newest run of each of the last 4 weeks and 12 months that have one (B-3). The host never
prunes on its own: `prune` belongs on the trusted machine that holds a key able to delete (B-3,
owner decision of 2026-11-20). Until that machine exists, the operator runs `aap-backup <env>
prune` on the host with such a key in `backup.env` for that one run. A late prune only costs
storage. `prune` forgets nothing (exit 1, naming the runs) while a run is dated more than an
hour in the future or its date cannot be read, because the retention counts from the newest run:
find out where it comes from (a wrong clock, a break-in), look up its snapshots with `restic
snapshots --tag <run>`, remove them with `restic forget <id>...`, and prune again. `verify`
leaves such a run out, `status` lists it but never as `latest_complete`, and `restore`, `inspect`
and `export` ask for the run by name (exit 1): on a server whose clock is slow it may be the newest
real one.

**A break-in on the VPS** must not destroy the backups (B-3): give the host a key that cannot delete
them, as above, and look at every run (`restic snapshots`; `status` shows only the last 30) before
the next `prune`. With the Google Cloud Storage role of the table above the key of the host can
delete objects, so there the protection is the bucket's *soft delete*: deleted objects stay
recoverable for its retention (7 days by default; set it longer than the time it takes to
notice). The final provider and its protection follow the test of B-3.

**Restoring after a lost server:** for an association's own server one command on a new VPS,
`install.sh --restore --backup-env <file>` (docs/CONTRACT.md section 7), with the old repository and
password in the file; it installs the release, restores the newest complete run and keeps the
association's installation id. For the project's VPS: `bootstrap.sh`, then `backup.env` with the
old repository and password, then `aap-backup <env> restore`. Point the DNS name at the new
server.

**Leaving a hosting:** the hosting runs `aap-backup <env> export` and hands over the folder and its
password; the association runs `install.sh --restore` on its own server with a file of two lines,
`RESTIC_REPOSITORY=<the folder>` and `RESTIC_PASSWORD=<the password>` (install/README.md).

## Rollback

- **The migration first** (epic E17 H6). `deploy.sh` starts the database (a release that changes
  its definition recreates it here), then runs `python -m src.core.startup migrate` of the new
  image in a one-off container `aap-<env>-migrate`, within `MIGRATION_TIMEOUT_SECONDS` (`aap.conf`,
  default 900; killed 30 s after the limit if it does not stop). The release that ran before keeps
  serving meanwhile. If the step fails (exit code 10, 11, 12, or the time limit), the deploy stops
  with the reason: no new backend started, so nothing to roll back. After the time limit it also
  ends the migration's server process (`application_name` `aap-migrate`), so it stops holding
  its locks. One deploy of an environment runs at a time (the CI's concurrency group per
  environment); do not run `install/update.sh` by hand while a deploy of the same environment
  runs, since both use the container name `aap-<env>-migrate`.
- **Automatic rollback.** Then `deploy.sh` starts the new release with `docker compose up
  --wait`. The backend healthcheck calls `/health/ready`, which also checks the database. If the
  release is not healthy within 180 s, the script prints the backend logs, redeploys the previous
  SHA of that environment and fails the workflow run. A release that gets ready within the 120 s
  start period turns healthy within about 2 s (the fast checks of the start period); its
  migrations already ran in the step before, so its start is short. One that is not ready by then
  is next checked 2 minutes later, past the 180 s, so the wait ends and the deploy rolls back.
- **Manual.** Run *Deploy* with an older SHA. The SHAs that ran are listed on the repository's
  *Deployments* page, or with `ssh deploy@164.68.121.228 status`. The run takes the image CI
  attested for that commit of `main`; a pull request's head is not attested, so it is deployed
  only by its pull request's CI (push to it again).
- **Schema.** Migrations must stay backward compatible (expand/contract): they now run while the
  previous release still serves. At startup, `python -m src.core.startup migrate` upgrades the
  database (a no-op when the deploy's migration step ran it). When the database is already *newer* than
  the image (a rollback), it logs `migrations_skipped_schema_ahead` and skips the upgrade instead
  of crashing.
- **Rolling back past epic E13 R3** (migration 031, a meter without a start) is safe until a
  building is imported with meters that have no initial value or serial number: the older code
  expects both. Before such an import, its readings simply count as `HISTORY` (the column's
  default).

- **Rolling back past epic E14 K1** (migration 037, objects of several kinds): an older release
  does not know `property_apartments.kind`. Once a parking space or a garage exists, it picks the
  wrong object by number and fails on a `NULL` entrance (for example every request of a garage
  owner and the board's people list). This includes the **automatic** rollback of `deploy.sh`
  after a failed health check: once such objects exist (on dev and the public demo after the demo
  gets them, epic E14 PR 5), an automatic rollback to a release before E14 breaks those screens,
  so a failed deploy after that point is fixed forward. A deploy takes no extra backup (the
  newest scheduled one is at most 6 hours old, section "Backups"), and deploys never run a
  downgrade; the downgrade of 037 refuses while objects of another kind exist,
  which protects a manual `alembic downgrade` only. Until then an automatic rollback stays safe:
  no object of another kind exists.

- **Rolling back past epic E14 K2** (migration 038, targets by kind): an older release cannot
  load a post or a poll with `target_scope` `KINDS` or `ALL_OBJECTS` (an unknown enum value), so
  the feed and the poll list fail for everyone once such a row exists. The downgrade of 038
  refuses while such rows exist (posts, polls and maintenance notices); deploys never run a
  downgrade, so after the first such post a failed deploy is fixed forward.

## Host configuration as code

A VPS is set up and changed only from the repository, so that a new one can be built without
anybody's memory (owner rule, 2026-11-13; AGENTS.md, section 3).

- **Nothing is changed on a VPS by hand.** A change is a commit in `deploy/` plus the script that
  applies it; the scripts are idempotent, so a re-run is always safe. Releases of the app arrive
  by the deploy pipeline; everything outside a release (the edge proxy, systemd units, host-wide
  settings, the directory layout) is applied by `bootstrap.sh` as root.
- **Secrets never enter the repository.** `bootstrap.sh` generates them on the host into
  `/opt/aap/<env>/.env`; this document lists their names only. The owner keeps a copy in a
  password manager (docs/BACKLOG.md B-3).
- **Secrets reach the containers as files, not as environment variables** (epic E17 H7).
  `.env` stays the one place they are kept (lines `KEY=value`; a value in single or double
  quotes is taken without them; no `export`, no comment after a value); before every start `deploy.sh` writes each into
  `/opt/aap/<env>/secrets/<NAME>` and refuses to start without `POSTGRES_PASSWORD`,
  `JWT_SECRET_KEY` or `AUTH_HASH_SECRET`. The deploy compose file mounts them as Compose secrets
  at `/run/secrets/<NAME>` (the backend reads that directory, PostgreSQL its
  `POSTGRES_PASSWORD_FILE`), so `docker inspect` shows none of them, and `DATABASE_URL` holds no
  password (the backend adds `DATABASE_PASSWORD`). A label of the backend with a hash of the
  files (`aap.secrets-revision`) makes a changed secret recreate it on the next deploy, also of
  the same release (Compose does not notice a changed secret file): changing a secret of the
  backend is "edit `.env`, deploy again". `POSTGRES_PASSWORD` is different: PostgreSQL reads it
  only when it creates the database, so it changes only after `ALTER ROLE app PASSWORD '...'` in
  the database, then in `.env`, then a deploy.
- **One file per host, without secrets:** `deploy/hosts/<name>.env` (`PUBLIC_IP`, `HTTPS_PORT`,
  `DISK_BUDGET_GB` and the host-wide flags). The current VPS is `vps1`.
- **Host-wide settings are opt-in.** Swap (`HOST_SWAP_SIZE`) and the size of the system journal
  (`HOST_JOURNAL_MAX`) affect every service on the host, so they are applied only when the host
  file sets them. Containers and files of the project are always configured.
- **A log of what was applied:** `deploy/HOST_CHANGELOG.md` in the repository (date, host,
  commit, action, who, result) and `/opt/aap/host-history` on the host (every run of
  `bootstrap.sh`).
- **A drift check:** `deploy/host/check.sh --host hosts/<name>.env` (as root, read-only) compares
  the host with the repository: the installed edge files, scripts and units, the HTTPS port, the
  disk budget, the secrets being present, the files directories, the limits and log rotation of
  the running containers, the host-wide settings. Every `DIFF` is fixed by re-running
  `bootstrap.sh`.

### Applying a change to a host

As root on the VPS, from the `deploy/` directory of a commit on `main`:

```bash
sha=<commit on main>
rm -rf /root/aap-deploy && mkdir -p /root/aap-deploy
curl -fsSL "https://codeload.github.com/Chemoday/apartment-association-platform/tar.gz/$sha" \
  | tar -xz -C /root/aap-deploy --strip-components=1 --wildcards '*/deploy/*'
cd /root/aap-deploy/deploy
bash bootstrap.sh --host hosts/vps1.env --source-sha "$sha"
bash host/check.sh --host hosts/vps1.env
```

`bootstrap.sh` validates the new Caddyfile before it replaces the running one. When the edge
compose file changed, the edge container is recreated: dev and prod are unreachable for a few
seconds. Then add a line to `deploy/HOST_CHANGELOG.md`.

**A change of the SSH gate's command** (task 011, 2026-12: `deploy <env> <sha> <digest>` instead
of `deploy <env> <sha>`) reaches the host only with `bootstrap.sh`, and the old gate refuses the
new command (and the new gate the old one). The order: merge the pull request; its CD deploy to
dev fails at the old gate; run `bootstrap.sh` with the merge commit as above; re-run the failed
Deploy job; add the line to `deploy/HOST_CHANGELOG.md`. Of the live releases placed before (no
`DEPLOY_FROM`), `bootstrap.sh` marks a commit of `main` and gives any other one the `deploy/` of
its own commit of `main`, so a branch's own scripts never run again. It removes no release,
whatever GitHub answers. It first needs readable deploy state, `--source-sha`, GitHub to place
both that commit and prod's current one on `main` (a wrong `REPO` names another repository, a
wrong `--source-sha` another commit), and a plain answer for every live release; it waits for
the deploy lock and checks each release again right before it changes it; otherwise it stops
before changing anything. Releases no environment needs are left to the clean-up.

### A new VPS from scratch

1. A VPS with Ubuntu 24.04 (systemd, `flock` from util-linux), Docker with the Compose plugin,
   `curl`, `python3`, `openssl`.
2. A host file `deploy/hosts/<name>.env` (copy `vps1.env`), committed to `main`.
3. A new CI key pair: the private half goes into the repository secret `DEPLOY_SSH_KEY`, the
   public half to the host as `ci_deploy.pub`.
4. As root, the commands of "Applying a change to a host" with
   `DEPLOY_PUBKEY_FILE=/root/ci_deploy.pub` in front of `bash bootstrap.sh`. This creates the
   `deploy` user and the `/opt/aap` layout, generates the database password, the login secrets
   (`JWT_SECRET_KEY`, `AUTH_HASH_SECRET`) and the health key (`HEALTH_TOKEN`) per environment,
   creates the files directories and the edge networks (`aap-edge-prod`, `aap-edge-dev` and the
   old shared `aap-edge`, "Topology"), starts Caddy, installs the disk check and applies the
   host-wide settings the host file asks for. Re-running it is safe: existing secrets, deploy
   state and certificates are kept, missing secrets are added, and the CI key is kept unless a
   new one is passed.
5. GitHub repository settings (below), with `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` of the new host.
6. Deploy a commit to dev, then promote it to prod (Pipeline). The data of an old host come back
   with `aap-backup <env> restore` (section "Backups").
7. A line in `deploy/HOST_CHANGELOG.md`.

### GitHub repository settings

- Secrets: `DEPLOY_SSH_KEY` (private half of the CI key) and `DEPLOY_KNOWN_HOSTS` (the VPS
  ed25519 host key, verified against `/etc/ssh/ssh_host_ed25519_key.pub`).
- Variables: `DEPLOY_HOST`, `DEV_URL`, `PROD_URL`, `FRONTEND_REPOSITORY` (frontend sync).
- Secret `FRONTEND_SYNC_TOKEN`: a token that reads the frontend repository and writes this one
  (pushes and pull requests of the Frontend sync workflow must start CI).
- Environments: `dev`, and `production` restricted to the `main` branch.

## The simple install on an association's own VPS (`install/`)

Epic E13, tasks R5a and R5b (docs/epics/E13_ROLLOUT.md sections 3 and 4). Everything above this
section is the project's own VPS; this section is the install an association runs on its own
server. The guide for its administrator is `install/README.md`. The install reuses the deployment
of the project instead of copying it: one environment named `site`, deployed by `deploy/deploy.sh`.

### Versions and releases (R5b)
An association's installation follows a **version**, never `main`. A version is a git tag
`vX.Y.Z` on a commit of `main`; while the platform is below 1.0, `Y` grows for new features or
migrations and `Z` for fixes only.

- **Before a release,** the pinned third-party images (the database, the edge proxy and the base
  images of the `Dockerfile`; "Resource limits and disk hygiene") are compared with their tags'
  current digests; a newer one is moved in a pull request and runs on dev first, so security fixes
  of those images reach the installations with the next version.
- **Releasing** is the owner's decision (the agent tags only on request), for a commit of `main`
  that already ran on dev: `git tag -a v0.2.0 <sha> -m "v0.2.0"` and `git push origin v0.2.0`. The
  workflow `.github/workflows/release.yml` then:
  1. refuses a tag that is not `vX.Y.Z` (no leading zeros), a commit that is not on `main` or
     is published already under another version, a version that is published already, or a
     version that is not above every published release;
  2. waits (up to 40 minutes) until CI has pushed the image of that commit, `ghcr.io/<repo>:<sha>`,
     and adds the tag `vX.Y.Z` to that same image (no rebuild: the version runs the bits that ran
     on dev);
  3. builds the release files with `.github/scripts/build-release.sh <version> <sha> <dir>` from
     the commit (`git archive`, so only committed files) and publishes a GitHub Release `vX.Y.Z`
     with notes generated from the merged pull requests and two files:
     - `install.sh`: `install/install.sh` with `RELEASE_VERSION="vX.Y.Z"`, so it installs the
       version it came with;
     - `aap-release.tar.gz`: the top directory `aap-vX.Y.Z/` with `deploy/` (without the files
       of the project's own VPS, `deploy/hosts/` and `deploy/HOST_CHANGELOG.md`), `install/` (the
       same baked `install.sh`), a `VERSION` file of two lines, `VERSION=vX.Y.Z` and
       `COMMIT=<sha>`, and `release.json`;
     - `release.json`: the version, the commit, the image and its digest, the required Docker,
       Compose and architecture, the newest migration (docs/CONTRACT.md);
     - `SHA256SUMS` of the three files above.

     Before that the image of the version is signed with cosign (keyless); its build provenance
     was attested by CI when it was built (epic E17 H8; how to verify both: docs/CONTRACT.md).
- **A published version is never moved or deleted:** installations refer to it. A broken version
  is followed by a new patch version. A release that failed before it was published (for example,
  the image never appeared) is retried by re-running the workflow; a draft left by a failed upload
  is deleted by that re-run (the tag stays) and published again.
- **Images:** the version tags stay in the registry for good. Installations pull the image by its
  digest and tag it with its commit on the server (below), so `deploy/cleanup.sh` finds it by the
  commit as on the project's VPS.
- The project's own dev and prod keep deploying commits (sections above).

### What gets downloaded
- **A version** (the default): the installer of the latest release,
  `https://github.com/<repo>/releases/latest/download/install.sh`, installs the version baked into
  it; `--version vX.Y.Z` picks another one. A copy of `install/install.sh` from the repository has
  no baked version and installs the latest release (`api.github.com/repos/<repo>/releases/latest`).
  The installer downloads `SHA256SUMS`, `release.json` and `aap-release.tar.gz` (each at most
  200 MB) of `releases/download/<version>/`, and before it unpacks anything checks that both files
  are listed in `SHA256SUMS` with their hashes (a file the list leaves out is refused too). It
  unpacks the archive with root's own owners and modes (never the archive's), keeps only the
  top-level `deploy/`, `install/` and `VERSION`, checks that `VERSION` is a plain file naming the
  version asked for and a full commit, and that `release.json` names the same version and commit
  and an image digest (otherwise it refuses with one line). The release goes to
  `/opt/aap/releases/<commit>/` with its `release.json` and the digest in `IMAGE_DIGEST`. The image
  is pulled and run by that digest, `ghcr.io/<repo>@sha256:...`, never by a tag, which could be
  moved (docs/CONTRACT.md section 1); it is also tagged `:<commit>` on the server, so the clean-up
  and the backups know it by its commit. A release placed before the digest was kept is downloaded
  again on the next run. The signature is not checked by the installer (cosign would be one more
  tool on a fresh server); an administrator who wants to checks it with the `cosign verify`
  command of docs/CONTRACT.md section 1 and the digest in `release.json`.
- **A commit of `main`, for trying a change before it is released** (the test VPS): `--ref <full
  sha>` downloads that commit's source archive from `codeload.github.com`, of which only `deploy/`
  and `install/` are kept, and its image `ghcr.io/<repo>:<sha>` (public, built by CI for every
  commit of `main`). Such a release has no `VERSION` file: the installer calls it
  `commit <first 12 characters>`. It has no `release.json` either, so the digest of its first pull
  is kept in `IMAGE_DIGEST` and used from then on: a later move of the tag changes nothing on the
  server. This is the one path that trusts a tag once; it is for testing only.
- Config and image always come from the same commit, as on the project's VPS. The deploy state
  (`current_sha`, `previous_sha`, `history`, `releases/<sha>/`) stays keyed by the commit, so
  `deploy.sh`, its rollback and the clean-up work unchanged; the version of the running release is
  the `VERSION` file of `releases/<current_sha>/`.

### The three phases of `install.sh`
1. **Prepare, without questions:** refuses unless run as root on x86_64 Debian or Ubuntu with the
   ports 80 and 443 free (or held by this installation's own proxy); installs Docker from
   Docker's apt repository when it is missing, and `curl`, `openssl`, `flock` when missing;
   downloads the release and pulls its image.
2. **The questions** (`install/README.md`), or their flags with `--yes`. The building's address
   is looked up with `find-building` (docs/API.md section 1) run in the downloaded image, so the
   installer uses the platform's own register provider.
3. **Install, unattended:** the layout below, secrets, the edge proxy, a swap file of 2 GB when the
   server has none and less than 4 GB of memory, the disk check timer, the deploy through
   `deploy.sh site <sha>` (health check and automatic rollback), then for a real installation
   `create-building`, the building template when the register found the building
   (`building-template --out - --from-register <code>`, docs/API.md section 1 "Filling the
   building of a new installation"; never over an existing file) and `create-chairman
   --email - --print-link` in the running backend (the address on its standard input). Importing the filled template is the administrator's
   next step, never the installer's (install/README.md).

### Layout (`/opt/aap`)

| Path | Contents |
| :--- | :--- |
| `aap.conf` | `AAP_ROOT`, `REPO`, `IMAGE`, `DISK_BUDGET_GB`, `ENVIRONMENTS=site` |
| `site/.env` (600) | Secrets: `POSTGRES_PASSWORD`, `JWT_SECRET_KEY`, `AUTH_HASH_SECRET`, `NOTIFICATIONS_HASH_SECRET`, `HEALTH_TOKEN` (hex, generated once, never rotated by a re-run) and `SMTP_PASSWORD` in single quotes, which `deploy.sh` removes when it writes the secret file (so a password may not contain `'`, `\` or a line break, nor start or end with a space) |
| `site/settings.env` (644) | The answers and the backend settings, no secrets (below) |
| `site/files/` | Uploaded files, owned by uid 1000, mode 700 |
| `site/building-template.csv` (644) | The building template the installer prefilled from the register (apartments and meters, no personal data); filled in by the chairman, imported by the administrator |
| `site/current_sha`, `previous_sha`, `history` | Deploy state, as on the project's VPS |
| `releases/<sha>/deploy/`, `releases/<sha>/install/`, `releases/<sha>/VERSION` | The current and the previous release (`VERSION` only in a release of a version) |
| `edge/` | The edge proxy: `deploy/edge/docker-compose.yml`, `caddy/Caddyfile` from `install/Caddyfile`, `caddy/site.caddy`, `.env` (`SITE_HOST`, `HTTPS_PORT=443`, `TLS_MODE`) |
| `bin/` | `install.sh`, `update.sh`, `uninstall.sh` of the release that runs (copied after a healthy deploy, and at once on the first install), `aap-disk-check` |
| `install.log` | One line per step of every install and update (below) |
| `restore.log` (600) | After `install.sh --restore`: the output of the restore, its steps and the tools' errors (an error of `pg_restore` may quote a value of the data, so root only) |

`site/settings.env` (every value shell-quoted, read by `deploy.sh` with `source`) holds:
`SITE_HOST`, `SITE_MODE` (`demo` or `real`; not `MODE`, which `deploy.sh` uses itself),
`PUBLIC_IP`, `INSTANCE_ID` (a random UUID, written once), `TLS_MODE`, `ENVIRONMENT=prod`,
`DEMO_MODE_ENABLED` and `SEED_DEMO_DATA` (both `true` in a demo, both `false` otherwise),
`FILES_IN_DEMO=false`, `ENABLED_PLUGINS` (`common.csv_export`, plus
`countries.ee.building_registry` for a building in Estonia, plus `common.email_smtp` with SMTP),
`PUBLIC_BASE_URL=https://<SITE_HOST>`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_FROM`,
`SMTP_TLS` (`starttls`, or `tls` on 465), `COUNTRY`. `SMTP_TLS=none` is refused at the start in
production, also without a login: a mail relay on the association's own network needs TLS too.

### Shared with the project's deployment
- **`deploy/deploy.sh`:** the settings of an environment come from `$ENV_DIR/settings.env` when
  that file exists, otherwise from the release's `environments/<env>.env` (dev and prod). The deploy
  compose file passes `ENVIRONMENT` (default: the environment's name), `PUBLIC_BASE_URL`, the
  `SMTP_*` settings and `NOTIFICATIONS_HASH_SECRET` on, all empty unless set.
- **`deploy/cleanup.sh`** keeps every live release by the rule of `deploy/releases.sh` (section
  "Server layout"): the environments of `ENVIRONMENTS` in `aap.conf` and any other that holds
  deploy state.
- **The edge proxy:** the edge rules of one site (upload limits, the reverse proxy) are
  `deploy/edge/site.caddy`, imported inside each site block by `deploy/edge/Caddyfile` and by
  `install/Caddyfile` with the backend's alias as argument (docs/CONTRACT.md section 1, "The edge
  site"); the timeouts are the global options of each Caddyfile. The edge compose file takes
  `SITE_HOST` besides `PROD_HOST` and `DEV_HOST`, none of them required by the compose file (each
  Caddyfile is validated before it is used). `TLS_MODE=internal` (the flag `--tls-internal`)
  makes Caddy use its own certificate authority, only for tests in containers that the internet
  cannot reach; it is kept on every re-run and update, and only `uninstall.sh --delete-data`
  leaves it.
- **The disk check** `deploy/host/aap-disk-check.*`, with `DISK_BUDGET_GB=15`.

### Running it again, updates and refusals
- **A re-run** reads `site/settings.env` as the defaults of the questions, keeps every secret,
  the `INSTANCE_ID` and the data, writes the new settings and deploys the same release again (or
  the one of `--version` or `--ref`). An installer of another version (downloaded from a release)
  keeps the installed version too and says how to change it with `update.sh`. The building is created only until it exists (`site/.building-done`); the chairman
  is invited on the first run and again only with `--invite-chairman` or a yes to that question
  (`site/.chairman-invited`), never because `--chairman-email` is repeated.
- **Demo and real never switch on the same data:** before writing anything, the installer refuses
  an answer that differs from the previous `SITE_MODE` while the database volume exists, and points to
  `install/uninstall.sh --delete-data`, which starts over. Should the settings and the data still
  disagree, the backend's own marker check refuses to start (`DEMO_ON_REAL_DATA`,
  `REAL_ON_DEMO_DATA`) in the deploy's migration step, and `deploy.sh` stops before the new
  release starts.
- **`update.sh [vX.Y.Z | <sha>] [--allow-downgrade]`** updates to the latest version, to the
  given version or to a commit of `main`. It downloads that release like phase 1, says so and
  stops when the installation runs it already, and otherwise runs that release's own
  `install.sh --yes --ref <sha>`: a re-run without questions, which keeps the answers, the public
  IP found before and an unchanged hostname without checking DNS again, copies the new scripts
  to `bin/` and deploys through `deploy.sh site <sha>`.
- **Updates move forward:** a version below the installed one is refused (by `update.sh` and by
  `install.sh --version`) unless `--allow-downgrade` is given, because migrations are never
  reversed and an older backend may not start on a newer database (then `deploy.sh` rolls back to
  the release that ran). Going back after a failed deploy is the automatic rollback of
  `deploy.sh`. A commit (`--ref`, or a commit given to `update.sh`) is not compared: that path is
  for testing. A commit older than the install has no installer and is refused.
- **Installations made before versions (R5a)** have an `update.sh` that takes only a commit: they
  move to a version once with `bash /opt/aap/bin/update.sh <the commit of that version>` (shown
  on its release page), and take versions from then on.
- **Refusals** print one line saying what to fix and exit non-zero: not root, not x86_64, not
  Debian or Ubuntu, a port in use, an own hostname that does not resolve to the server (with
  `--yes`; interactively the question is asked again), an invalid answer (every text answer is
  one line without control characters; `--public-ip` an IPv4 address).
- **`uninstall.sh --delete-data`** refuses a directory that holds no installation made by
  `install.sh` (`aap.conf` with `ENVIRONMENTS=site` and `site/settings.env`).

### The install log and the screen
`/opt/aap/install.log` (600) gets one line per step: time, step and outcome, for example
`2026-11-18T10:00:00Z install deploy ok sha=<sha> version=v0.2.0` (`version=` is empty for a
commit). It never holds a secret, the SMTP password,
the chairman's e-mail, the chairman's link or the address of the building. The SMTP password is
read without echo or from `--smtp-password-file`, never from the command line. The chairman's
link is printed to the terminal once, like `create-chairman --print-link`.

## Notes

- `DEMO_MODE_ENABLED=true` in both environments (`deploy/environments/<env>.env`), so reviewers
  can switch roles with `X-Demo-User-Id`. The deployed databases contain seeded demo data only,
  and their markers say so.
- **E-mail:** the backend is only an SMTP client of an external provider; no mail server runs in
  the image or on the VPS, and environments share nothing. When e-mail goes live (after a real
  login, docs/BACKLOG.md B-7), each environment gets its own `SMTP_*` values, `SMTP_FROM`,
  `PUBLIC_BASE_URL`, `NOTIFICATIONS_HASH_SECRET` (at least 32 bytes; it signs the unsubscribe
  links since N8, and the backend refuses to start without it) and `common.email_smtp` added to
  that environment's `ENABLED_PLUGINS` in `deploy/environments/<env>.env` (not in `.env`: the
  backend reads `ENABLED_PLUGINS` only from what `deploy.sh` exports;
  docs/epics/E1_NOTIFICATIONS.md 6.1). Prod without demo mode needs a fresh database: on the
  seeded one, marked `demo`, it refuses to start (`REAL_ON_DEMO_DATA`). The provider must sign
  the mail with DKIM, or large mail services ignore the one-click unsubscribe headers.
- **Building register (epic E12):** an Estonian association gets its building passport with
  `countries.ee.building_registry` in `ENABLED_PLUGINS`. `ENABLED_PLUGINS` is not a secret, so
  it is set per environment in `deploy/environments/<env>.env` (dev:
  `common.csv_export,countries.ee.building_registry` since 2026-11-15; prod: `common.csv_export`)
  and the compose file passes it on. The plugin calls
  only the public In-ADS address service (`inaadress.maaamet.ee`) and the building register
  (`livekluster.ehr.ee`) over HTTPS, without a key; the host needs outbound HTTPS to them.
- **Login secrets (epic E7):** the backend refuses to start without `JWT_SECRET_KEY` and
  `AUTH_HASH_SECRET` (at least 32 bytes each), and `deploy.sh` stops before anything starts when
  `/opt/aap/<env>/.env` lacks them (or `POSTGRES_PASSWORD`). `bootstrap.sh` generates them, and a re-run adds any that are missing (section "Applying
  a change to a host"); they are never written by hand.
  - Never rotate `AUTH_HASH_SECRET` casually: it signs everyone out and voids all open links and
    invitations.
- **Health key (epic E17):** `HEALTH_TOKEN` in `/opt/aap/<env>/.env`, generated the same way; it is
  optional for the start-up (without it `/health/detail` answers `404`), but when set it must be at
  least 32 bytes. Rotating it only means updating the uptime monitor.
- Troubleshooting (as root on the VPS):
  `docker compose -p aap-dev logs -f backend`, `cat /opt/aap/dev/history`,
  `docker logs aap-edge-caddy-1`, `journalctl -t aap-disk-check`,
  `bash host/check.sh --host hosts/vps1.env` from a copy of `deploy/`.

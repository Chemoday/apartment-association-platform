# The operator contract of an installation

What an operator's own tooling (a script, a scheduler, a tool that runs many installations) may
rely on from one version to the next (epic E17 H8). Everything else (the internals of
`install.sh`, `update.sh`, `deploy.sh` and the other scripts, the database schema, the Python
modules) may change in any version.

**Stability.** Below 1.0 a version is `v0.Y.Z`. Within the same `Y`, nothing listed here changes
or disappears. A new `Y` may add to it freely; a change or removal is named in the notes of the
release under "Contract". JSON outputs only gain fields within one `schema` value; a change of
meaning comes with a new `schema` value.

## 1. Releases

| What | Where | Detail |
| :--- | :--- | :--- |
| A version | a git tag `vX.Y.Z` on a commit of `main` and a GitHub Release of the same name | never moved or deleted (docs/DEPLOYMENT.md "Versions and releases") |
| The image | `ghcr.io/chemoday/apartment-association-platform:<version>` and `:<full commit>` | the same digest for both; amd64 only |
| Signature | cosign (v3 or newer to verify), keyless, by the release workflow on the version tag, after it checked that the version is the image CI built and attested | `cosign verify ghcr.io/chemoday/apartment-association-platform@<digest> --certificate-identity https://github.com/Chemoday/apartment-association-platform/.github/workflows/release.yml@refs/tags/<version> --certificate-oidc-issuer https://token.actions.githubusercontent.com` |
| Provenance | a build provenance attestation by CI, which built the image (`.github/workflows/ci.yml`, every image of `main`) | `gh attestation verify oci://ghcr.io/chemoday/apartment-association-platform@<digest> --repo Chemoday/apartment-association-platform --signer-workflow Chemoday/apartment-association-platform/.github/workflows/ci.yml` |
| `install.sh` | a release file | the installer of that version (docs/DEPLOYMENT.md "The simple install") |
| `aap-release.tar.gz` | a release file | `aap-<version>/` with `deploy/`, `install/`, `VERSION` and `release.json` |
| `release.json` | a release file, also inside the archive | below |
| `SHA256SUMS` | a release file | `sha256sum -c SHA256SUMS` over the three files above |

`release.json`, `schema: 1`:

```json
{
  "schema": 1,
  "version": "v0.3.0",
  "commit": "<40 hex>",
  "image": {"ref": "ghcr.io/chemoday/apartment-association-platform:v0.3.0", "digest": "sha256:<64 hex>"},
  "requires": {"docker_engine": "25", "compose": "2.20.2", "arch": ["amd64"]},
  "migrations": {"head": "043"}
}
```

Run an image by its digest. `requires` are the minimums the installer checks. `migrations.head` is
the newest migration of the release: a database at a newer revision belongs to a newer release
(a rollback runs on it, docs/DEPLOYMENT.md "Rollback").

**The edge site.** `deploy/edge/site.caddy` of the release (inside `aap-release.tar.gz`) holds the
edge rules of one installation of that release: the directives of one Caddy site (compression,
the request body limits, the reverse proxy). An operator imports it inside its own site block,
which sets the host and TLS:

```caddyfile
association.example.org {
	import /path/of/the/release/deploy/edge/site.caddy aap-<env>-backend
}
```

- **Argument:** one, the backend's alias on its edge network, `aap-<env>-backend` (section 2).
- **No global names:** no named snippet and no global options, and it imports nothing. Files of
  two releases import side by side into one configuration, so installations of release N and
  N-1 can stand behind one Caddy, each with the rules of its own release.
- **The enclosing site block** sets host-level directives only (`tls`, `header`, `log`): every
  route belongs to the file, which ends in a catch-all `handle` to the backend, and so does
  `encode`. Its named matchers all start with `aap_` (a later release may add more); the
  enclosing block defines none with that prefix.
- **From the global options** it needs only the server timeout `read_body` long enough for its
  largest upload (20 MB) on a slow link; the project's own edge uses `read_header 10s`,
  `read_body 3m`, `idle 2m` (`deploy/edge/Caddyfile`).
- **Caddy:** the version pinned in the release's `deploy/edge/docker-compose.yml` (2.x); each
  release's file is checked with it (`caddy validate`, also with two releases in one
  configuration).

## 2. An installation

| What | Contract |
| :--- | :--- |
| Compose file | `deploy/docker-compose.deploy.yml` of the release, project `aap-<env>`, services `backend` and `db`, started with `IMAGE_REF`, `APP_ENV` and `AAP_ROOT` in the environment and the settings of the environment |
| Settings | the environment variables the compose file passes on (docs/DEPLOYMENT.md, "Demo mode and the installation marker", "Uploaded files", "AI providers"); unknown ones are ignored |
| Secrets | kept in `<AAP_ROOT>/<env>/.env` (`KEY=value`): `POSTGRES_PASSWORD`, `JWT_SECRET_KEY`, `AUTH_HASH_SECRET` (required), `NOTIFICATIONS_HASH_SECRET`, `SMTP_PASSWORD`, `HEALTH_TOKEN`, `AI_GOOGLE_API_KEY`, `AI_GOOGLE_VERTEX_CREDENTIALS_B64`. `deploy.sh` writes them on every deploy into `<AAP_ROOT>/<env>/secrets/<NAME>`, mounted as Compose secrets at `/run/secrets`: tooling changes `.env`, never those files (docs/DEPLOYMENT.md "Host configuration as code") |
| Database | the named volume `aap-<env>_pgdata` (PostgreSQL of the release's database image) |
| Files | `<AAP_ROOT>/<env>/files`, owned by uid 1000, mode 700: `blobs/` (never changed once written), `tmp/`, `INSTANCE` |
| Networks | `aap-<env>_private` (internal) and `aap-edge-<env>` (external, created before the start; holds the edge proxy and this backend only); the backend answers on port 8000 under the alias `aap-<env>-backend` |
| Installation marker | `INSTANCE_ID` in the settings, the row of `core_instance` and the file `files/INSTANCE` must agree (docs/DEPLOYMENT.md "The installation marker") |

## 3. Health

| Route | Contract |
| :--- | :--- |
| `GET /health` | 200 while the process serves |
| `GET /health/ready` | 200 when the database answers, else 503; used by Docker and `deploy.sh --wait` |
| `GET /health/detail` | with `Authorization: Bearer <HEALTH_TOKEN>`: 200 or 503 with the JSON of docs/API.md section 16 (`status`, `database`, `migrations`, `marker`, `loops`, `probes`, `outbox`, `operating`); 404 without the key |

## 4. Start-up steps and exit codes

Run by the image's entrypoint in this order; each can also run alone in a one-off container of
the image (`docker compose run --rm --entrypoint python backend -m <module> ...`):

| Step | Exit codes |
| :--- | :--- |
| `python -m src.core.startup migrate`: the marker (read only), then the migrations | 0 done, 10 the marker refused, 11 the migrations or the reading before them failed, 12 no database connection within 30 s |
| `python -m src.core.instance`: the full marker check, claims a new database | 0 done, 10 the marker refused, 12 no database connection |
| `python -m src.core.instance show` | 0; prints the marker as JSON |

Any other error ends a step with exit code 1 and its traceback.

The server itself (after these steps) reads the operating mode of section 8 before it serves; when
it cannot within 30 s it stops with an error, and the container exits (Docker restarts it).

## 5. Operator commands

Run inside the backend (`docker exec aap-<env>-backend-1 python -m ...`; `docker exec -i` when a
command reads standard input). Their options and texts: docs/API.md sections 1, 7 and 12.

| Command | Result with `--json` |
| :--- | :--- |
| `src.modules.property create-building --name --address [--country --registry-code --reading-deadline-day]` | `{"building_id"}` |
| `src.modules.property find-building --address [--country]` | `{"candidates": [{"code", "address"}]}` (at most 10, maybe none) |
| `src.modules.auth create-chairman --email <address or -> [--force] [--print-link]` | `{"invitation_id", "mail": "sent" \| "failed" \| "not_possible"}`, plus `"link"` with `--print-link` |
| `src.modules.auth test-mail` | `{"chairmen", "sent"}`: one test e-mail to each active chairman |
| `src.app.filling building-template --out <file> ...` | `{"file", "apartments", "apartment_meters", "building_meters", "left_out": [{"number", "reason"}]}` |
| `src.app.filling import-building --file <csv or -> [--dry-run]` | `{"dry_run", "apartments", "parking_spaces", "garages", "apartment_meters", "building_meters", "areas_rounded"}` |
| `src.modules.files erase-deleted` | `{"erased"}`: every deleted file erased now instead of 14 days after its deletion (docs/API.md section 12). Refused (1) while read-only; 3 while the hourly clean-up runs, after erasing what it could: run it again. **Run it only after a complete backup, never while one runs**: a database dump older than the erasing still lists files as live that were deleted after it, and restoring that dump alone no longer finds them on the disk; restore the files of the same run with it |
| `src.core.operating status \| read-only-on \| read-only-off \| maintenance-set --starts-at --ends-at \| maintenance-clear` | the operating mode after the command (section 8) |
| `src.app.stats` | the statistics of the installation, an object with its own `"schema": "stats/1"`: sizes, mail and translation volumes, the outbox, and counts of accounts and of actions per UTC month, never data about a person (docs/API.md section 17). Read-only; exit codes 0, 5 and 12 only |

**Exit codes**, the same for every command:

| Code | Meaning | `error.code` |
| :--- | :--- | :--- |
| 0 | done (`create-chairman` also when its e-mail failed: the invitation exists) | |
| 1 | refused by the state of the installation (a building exists, an active chairman without `--force`, no chairman to mail, read-only for `erase-deleted`, ...) | `REFUSED` |
| 2 | invalid input: an option's value or a file | `INVALID_INPUT` |
| 3 | an outside service does not answer usably (the register; the mail server for `test-mail`), or the clean-up of files holds its lock (`erase-deleted`) | `UNAVAILABLE` |
| 4 | not set up for it: no register provider of the country, no e-mail plugin, demo mode without mail, or settings that are invalid or incomplete (the reason on standard error) | `NOT_CONFIGURED` |
| 5 | failed unexpectedly; the traceback is on standard error | `FAILED` |
| 12 | no database connection within 10 s | `DATABASE_UNREACHABLE` |

A command line the argument parser cannot read is also 2, with its usage text on standard error
and no JSON.

**`--json`.** Standard output then holds exactly one line, the JSON object below, and nothing
else; logs always go to standard error. Without `--json` the output is text for a person and may
change; `find-building` prints its own JSON line (`{"status": ...}`, docs/API.md section 1), kept
for older installers.

```json
{"schema": "operator-command/1", "command": "create-chairman", "ok": true, "exit_code": 0,
 "result": {"invitation_id": "<uuid>", "mail": "sent"}, "warnings": [], "error": null}
```

`error` is `{"code": "<from the table>", "message": "<for a person>", "details": [...]}`, with
`details` only where a command lists several problems (`import-building`); `result` is `null` on
an error. Neither holds personal data: no e-mail address, no name; the link of `create-chairman`
only with `--print-link`. `building-template --out -` writes the template itself to standard
output, so it does not take `--json` (2).

**An address never on a command line.** `create-chairman --email -` reads the address from the
first line of standard input, so that it shows in no process list and no shell history.

## 6. Backups

`deploy/host/aap-backup.sh <env> backup | verify | restore [--replace-data] [--app-secrets-only]
[--from <env>] [<run>] | inspect [--from <env>] [<run>] | export --to <dir> --password-file <file>
[--json] [<run>] | status | prune` with the `backup.env` of docs/DEPLOYMENT.md "Backups", where each
command is described. `AAP_BACKUP_ENV=<file>` reads the restic settings from that file instead of
`<env>/backup.env`.

| Exit code | Meaning |
| :--- | :--- |
| 0 | done |
| 1 | failed |
| 2 | usage |
| 3 | the backup is incomplete (`verify`) |
| 4 | the restore target holds data (`restore` without `--replace-data`) |
| 5 | the repository cannot be read: unreachable, or a wrong password |
| 6 | no complete run (or the named run is not there) |
| 7 | the export target exists: `<dir>` not empty, or `<file>` |
| 8 | not enough free space for the export |

**JSON:** `status` prints one line, `schema: "backup-status/2"`:

```json
{"schema": "backup-status/2", "runs": 2, "latest_complete": "run-20261205T060000Z",
 "complete": [{"run": "run-20261205T060000Z", "safety": false,
               "db_bytes": 5242880, "files_bytes": 104857600, "files_count": 412}]}
```

`runs` counts every run, complete or not; `complete` holds the last 30 complete ones, the oldest
first. The sizes (since v0.3.0) are what the run holds, not what it added to the repository:
`db_bytes` the uncompressed database dump, `files_bytes` and `files_count` the stored files (a
photo has two) and the small marker `files/INSTANCE`; `null` where the snapshot does not say it.
A run dated more than an hour in the future, or without a readable date, is never
`latest_complete`. While a complete one that is not a safety run is there, `restore`, `inspect` and
`export` need the name of the run (else exit 1); `prune` refuses for any such run (exit 1).

`inspect` prints one line
`{"schema": "backup-inspect/1", "run", "migrations_head", "country"}`; `export --json` one line
`{"schema": "backup-export/1", "run", "repository", "snapshots": {"db", "files", "config"},
"sizes": {"db_bytes", "files_bytes", "total_bytes"}, "carried": {"env": [...], "settings": [...]},
"migrations_head"}` (names of the keys carried, never values; `null` where not known).

**What leaves with an export or `--app-secrets-only`** (task 016 of the operator): of `.env` only
`JWT_SECRET_KEY`, `AUTH_HASH_SECRET` and `NOTIFICATIONS_HASH_SECRET`, the secrets the data depend
on; of `settings.env` only `COUNTRY`. The list is the rule: a key added later stays behind unless
a release adds it here. `restore` without the flag keeps taking the backup's whole `.env`.

**Never in a backup:** the operating mode of section 8 (and the chat messages, which live 2
hours). A restore, and `install.sh --restore`, always gives a writable installation without a
maintenance notice.

**The image part:** `python -m src.app.backup dump-options` (one `pg_dump` option per line),
`python -m src.app.backup check --files-list <file>` (JSON `schema: "backup-check/1"`; 0
complete, 3 incomplete) and `python -m src.app.backup knows-revision <revision>` (0 when the
release can run on a database at that migration, 3 when it is newer than the release).

## 7. Moving an association to a fresh server: `install.sh --restore`

```bash
bash install.sh --restore --backup-env <file or -> [--backup-run <run>] [--backup-from <env>]
    [--version <vX.Y.Z>] [--host <name> | --no-domain] [--smtp-... | --no-smtp] [--country <XX>] [--yes]
```

On a server without an installation it installs a release and restores into it one run of a
backup: the association's own, or the export a hosting handed over (section 6). The result is the
same association, its database, files and installation id (`core_instance`, `files/INSTANCE` and
`INSTANCE_ID` agree), with this server's host name; everyone signs in as before.

- **`--backup-env`:** a file (or `-`, standard input, with `--yes`) of `KEY=VALUE` lines for
  restic: `RESTIC_REPOSITORY` (a folder on this server, such as an export, or a storage URL),
  `RESTIC_PASSWORD`, and the storage keys a URL needs. Never on the command line; copied into a
  private folder for the run and deleted after it, never into the installation.
- **The run:** the newest complete one, or `--backup-run`; `--backup-from <env>` when the backup
  was made of another environment name than `site` (an export is always `site`).
- **The release:** `--version` (default: as without `--restore`), checked before anything is
  installed: the release must know the backup's migration (`knows-revision`), so it is the
  backup's version or newer.
- **Taken from the backup:** the data, the files, the installation id and the three secrets of
  section 6; the country unless `--country` is given. Not taken: the host name, the mail
  settings and every other secret, which come from the options (or are made anew).
- **Asks** only the host name and the mail, like an install; with `--yes` and the options it asks
  nothing. It refuses the demo mode, the building and the chairman options.
- **Exit codes:** 0 done, 1 failed (also when the restore fails after the empty installation
  started: `uninstall.sh --delete-data`, then again), 2 usage, 3 the backup cannot be read, 4 no
  complete run in it (or not the named one), 5 the release is too old: older than the backup's
  migration, or from before `--restore` (its `aap-backup` has no `inspect`), 6 this server already
  has an installation.

## 8. Read-only mode and the maintenance notice

For a restore, a move to another server or a long migration (read-only: the site stays readable
while every change is refused), and ahead of planned work (a notice in the app). What each does
for people: docs/API.md section 18.

```bash
docker exec aap-<env>-backend-1 python -m src.core.operating <command> --json
```

| Command | Does |
| :--- | :--- |
| `status` | changes nothing |
| `read-only-on` | refuses every change; returns once the backend of the container applies it |
| `read-only-off` | accepts changes again; returns once the backend of the container applies it |
| `maintenance-set --starts-at <time> --ends-at <time>` | the notice of planned work, in place of any earlier one; times in ISO 8601 with a zone (`2027-01-05T00:00:00Z`) |
| `maintenance-clear` | removes the notice |

**Result** of every command (`operator-command/1`, section 5), the mode after it ran:

```json
{"read_only": true, "read_only_since": "2027-01-05T00:00:00Z",
 "maintenance": {"starts_at": "2027-01-05T00:00:00Z", "ends_at": "2027-01-05T03:00:00Z"}}
```

`maintenance` is `null` without a notice and once its end has passed; times are UTC. Exit codes:
0; 2 (`INVALID_INPUT`) for a notice against its rules: a time without a zone or not ISO 8601, an
end not after the start or already past, longer than 7 days, a start more than 14 days ahead;
3 (`UNAVAILABLE`) when the backend of the container answers but has not applied read-only
within 10 s (the change is stored all the same: check the backend, then run the command again);
5 and 12 as in section 5. Switching to the state it is in is 0 and changes nothing (the time
read-only began stays).

**Applied when it returns.** `read-only-on` and `read-only-off` (a repeated one too) ask the
backend of the same container (`GET /api/v1/operating-mode` on port 8000) until it applies the
mode, 10 s at most, so after exit code 0 the backend refuses, or accepts, writes; an answer that
is an error counts as not applied (3). Run in a container without a running backend (a
one-off container, a stopped backend) it stores the change, warns (`warnings`), and the backend
applies it when it starts.

- **Refused write:** `503` with `{"error_code": "READ_ONLY", ...}` (docs/API.md section 0) on
  every request but `GET`, `HEAD` and `OPTIONS`, except signing in and out and the translation of
  what people read (the list: docs/API.md section 18).
- **Background work** that creates data, sends messages or deletes what cannot come back pauses:
  no e-mail, Telegram or push goes out while read-only, except sign-in links; no account is erased
  and no file is removed from the disk (they wait until read-only ends), so a backup or a move
  taken meanwhile copies no erasure and no file removal in progress. Every deletion due
  meanwhile, personal data included, happens within an hour after read-only ends: keep read-only
  as short as the work it is for. The purge of chat messages after 2 hours, the clean-ups of the
  AI and translation caches, the event relay (with its purge of published events a year old) and
  the health probes continue (docs/API.md section 18). Changed in the version after v0.2.1: before
  it, erasures and file deletions continued in read-only.
- **A restart** of the backend keeps both: they live in the database, and the backend reads them
  before it serves (it does not start without them). **A restore never carries them** (section 6).
- **Seen in** `/health/detail` (`operating`, section 3, read on every call) as the running
  backend applies them; the notice goes to the app's users by `GET /api/v1/operating-mode`, the
  text being the app's own.
- **A write already running** when `read-only-on` returns may still finish within its request,
  and a clean-up pass already running finishes its current round (the files janitor removes at
  most a few hundred files; account erasures and the weekly comparison of the files stop at their
  next item): wait a minute before a backup that must hold everything.

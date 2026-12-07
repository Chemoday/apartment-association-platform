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
| `GET /health/detail` | with `Authorization: Bearer <HEALTH_TOKEN>`: 200 or 503 with the JSON of docs/API.md section 16 (`status`, `database`, `migrations`, `marker`, `loops`, `probes`, `outbox`); 404 without the key |

## 4. Start-up steps and exit codes

Run by the image's entrypoint in this order; each can also run alone in a one-off container of
the image (`docker compose run --rm --entrypoint python backend -m <module> ...`):

| Step | Exit codes |
| :--- | :--- |
| `python -m src.core.startup migrate`: the marker (read only), then the migrations | 0 done, 10 the marker refused, 11 the migrations or the reading before them failed, 12 no database connection within 30 s |
| `python -m src.core.instance`: the full marker check, claims a new database | 0 done, 10 the marker refused, 12 no database connection |
| `python -m src.core.instance show` | 0; prints the marker as JSON |

Any other error ends a step with exit code 1 and its traceback.

## 5. Operator commands

Run inside the backend (`docker exec aap-<env>-backend-1 python -m ...`; `docker exec -i` when a
command reads standard input). Their options and texts: docs/API.md sections 1 and 7.

| Command | Result with `--json` |
| :--- | :--- |
| `src.modules.property create-building --name --address [--country --registry-code --reading-deadline-day]` | `{"building_id"}` |
| `src.modules.property find-building --address [--country]` | `{"candidates": [{"code", "address"}]}` (at most 10, maybe none) |
| `src.modules.auth create-chairman --email <address or -> [--force] [--print-link]` | `{"invitation_id", "mail": "sent" \| "failed" \| "not_possible"}`, plus `"link"` with `--print-link` |
| `src.modules.auth test-mail` | `{"chairmen", "sent"}`: one test e-mail to each active chairman |
| `src.app.filling building-template --out <file> ...` | `{"file", "apartments", "apartment_meters", "building_meters", "left_out": [{"number", "reason"}]}` |
| `src.app.filling import-building --file <csv or -> [--dry-run]` | `{"dry_run", "apartments", "parking_spaces", "garages", "apartment_meters", "building_meters", "areas_rounded"}` |
| `src.app.stats` | the statistics of the installation, an object with its own `"schema": "stats/1"`: sizes, mail and translation volumes, the outbox, and counts of accounts and of actions per UTC month, never data about a person (docs/API.md section 17). Read-only; exit codes 0, 5 and 12 only |

**Exit codes**, the same for every command:

| Code | Meaning | `error.code` |
| :--- | :--- | :--- |
| 0 | done (`create-chairman` also when its e-mail failed: the invitation exists) | |
| 1 | refused by the state of the installation (a building exists, an active chairman without `--force`, no chairman to mail, ...) | `REFUSED` |
| 2 | invalid input: an option's value or a file | `INVALID_INPUT` |
| 3 | an outside service does not answer usably (the register; the mail server for `test-mail`) | `UNAVAILABLE` |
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

`deploy/host/aap-backup.sh <env> backup | verify | restore [--replace-data] [--from <env>] [<run>]
| status | prune` with the exit codes and the `backup.env` of docs/DEPLOYMENT.md "Backups";
`status` prints JSON (`schema: "backup-status/2"`). The image part:
`python -m src.app.backup dump-options` (one `pg_dump` option per line) and
`python -m src.app.backup check --files-list <file>` (JSON `schema: "backup-check/1"`; 0
complete, 3 incomplete).

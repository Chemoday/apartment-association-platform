# Host changelog

What was applied to which VPS, when and from which commit. Everything applied to a VPS comes from
the repository (`deploy/`, rule in AGENTS.md and docs/DEPLOYMENT.md "Host configuration as code");
this log says when it happened. Add a line for every run of `bootstrap.sh` and for every other
action on a host as root, in the same pull request that asks for it or right after it is done.
Deploys of the app are not listed here: they are recorded by GitHub (Deployments) and in
`/opt/aap/<env>/history` on the host.

Never write secrets here.

| Date | Host | Source commit | Action | By | Result |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-10-25 | vps1 | 52fe99f | First `bootstrap.sh` (`PUBLIC_IP=164.68.121.228 HTTPS_PORT=8443`), CI deploy key | owner | dev and prod running |
| 2026-11-05 | vps1 | e30a7a5 | Login secrets `JWT_SECRET_KEY`, `AUTH_HASH_SECRET` added to `/opt/aap/{dev,prod}/.env` by the one-liner of docs/DEPLOYMENT.md (by hand, before this log existed) | owner | deploys with E7 healthy |
| 2026-11-05 | vps1 | - | `/opt/aap/aap.conf`: `REPO` and `IMAGE` changed to the new repository name by hand (before this log existed; `bootstrap.sh` writes the same values) | owner | deploys pull the new image path |
| 2026-11-12 | vps1 | - | Read-only measurements for epic E11 (disk, memory, logs, images); nothing changed | agent | docs/cli_planning/2026-11-12-file-storage-and-backups.md |
| 2026-11-13 | vps1 | deafbb2 | Deploy of #126 to dev (CI): container limits and log rotation on dev; the first `deploy/cleanup.sh` removed 15 images and 39 release directories | CI | dev healthy; prod untouched |
| 2026-11-13 | vps1 | deafbb2 | `bootstrap.sh --host hosts/vps1.env --source-sha deafbb2...` as root (runbook "Applying a change to a host"), agent on the owner's instruction: new Caddyfile (body limits, timeouts), edge container recreated, `ssh-gate` reinstalled, `files/` directories, `aap-disk-check` timer | agent | `host/check.sh`: all OK except prod containers without limits (prod still runs c6e8706 until it is promoted); dev and prod `/health/ready` 200; a 2 MB body to dev gets 413 |
| 2026-11-13 | vps1 | 5fa04f2 | `bootstrap.sh --host hosts/vps1.env --source-sha 5fa04f2...` as root, agent on the owner's instruction: the Caddyfile of #129 (20 MB for `POST /api/v1/documents`), reloaded without recreating the edge container | agent | `host/check.sh`: OK except the prod containers (prod still on c6e8706); on dev a 5 MB PDF uploads (201), a 21 MB one gets 413 |
| 2026-11-30 | vps1 | - | `AI_GOOGLE_API_KEY`, `AI_GOOGLE_VERTEX_PROJECT` and `AI_GOOGLE_VERTEX_LOCATION` (the owner's Vertex AI express mode key, epic E15) appended to `/opt/aap/dev/.env` over SSH from a local file, values never printed; backup `/opt/aap/dev/.env.bak-2026-11-30`; prod untouched | agent | names checked with `cut -d= -f1`; mode 600, owner `deploy`; used once `deploy/environments/dev.env` enables `common.ai_google` |
| 2026-12-04 | vps1 | 95697b3 | `bootstrap.sh --host hosts/vps1.env --source-sha 95697b3...` as root (runbook "Applying a change to a host"), agent under the owner's authority for epic E17: edge networks `aap-edge-prod` and `aap-edge-dev` created (the old `aap-edge` kept for rollbacks), the edge container recreated from `networks.project.yml` with `cap_drop: [ALL]`, `NET_BIND_SERVICE` and `no-new-privileges` (#254, H1, H2). Dev had been deployed from the pull request before (its `deploy.sh` created `aap-edge-dev`) | agent | dev and prod answer 200; dev backend on `aap-dev_private` and `aap-edge-dev` only, cannot resolve `aap-prod-backend`, database without a route out. `host/check.sh`: all OK except prod containers without limits (prod still runs c6e8706, as before) |
| 2026-12-04 | vps1 | 7b925a1 | `bootstrap.sh --host hosts/vps1.env --source-sha 7b925a1...` as root (runbook "Applying a change to a host"), agent under the owner's authority for epic E17: `HEALTH_TOKEN` generated for dev and prod (#256, H4; value never printed); the edge container unchanged | agent | after the CD deploy of 7b925a1, `GET /health/detail` with the key (called on the host) answers 200: database, migrations 043, marker, outbox, 13 loops and the probes `database_write` and `files_write` ok; `host/check.sh` all OK except prod containers without limits (prod still runs c6e8706) |
| 2026-12-05 | vps1 | - | `/opt/aap/dev/backup.env` written over SSH from a local file (root, 600; values never printed): restic repository `vps1-dev` in the owner's Google Cloud Storage test bucket, its password and an HMAC key of a service account limited to that bucket (#259, E13 R6). The repository password is also kept by the owner | agent | before the merge, the branch script run by hand: `backup` (35 s, repository created), `status`, `verify` (23 s, the release check complete) |
| 2026-12-05 | vps1 | 8765aac | Restore test in a throwaway environment `rt` (settings of dev without the seed and the AI plugin, its own secrets and `INSTANCE_ID`), deployed by `deploy.sh`, then `aap-backup rt restore --from dev`; afterwards its containers, volume, networks and `/opt/aap/rt` removed | agent | restored in 42 s: the same counts as dev (1 building, 9 apartments, 8 users, 63 readings, 3 file rows), the marker and `INSTANCE_ID` of dev adopted, its own database password kept, healthy; nothing of `rt` left |
| 2026-12-05 | vps1 | 7e1c6f0 | `bootstrap.sh --host hosts/vps1.env --source-sha 7e1c6f0...` as root: `/opt/aap/bin/aap-backup` and the units `aap-backup@`, `aap-backup-verify@` installed; the timers of dev enabled (dev has `backup.env`), prod's stay off | agent | `aap-backup@dev.service` run once: success; `host/check.sh`: backups OK (dev on, prod off), all OK except prod containers without limits (prod still runs c6e8706) |
| 2026-12-07 | vps1 | ee6577f | `bootstrap.sh --host hosts/vps1.env --source-sha ee6577f...` as root (runbook "Applying a change to a host"), agent after the owner merged #268: the edge rules as the file `edge/caddy/site.caddy` imported by each site block (docs/CONTRACT.md section 1, "The edge site"), the old `edge/caddy/environment.caddy` removed; Caddy reloaded, the edge container not recreated | agent | `host/check.sh`: OK except the prod containers (prod still on c6e8706, as before); `caddy adapt` in the edge container: dev to `aap-dev-backend:8000`, prod to `aap-prod-backend:8000`, both with the limits 4/20/8/2/1 MB; a 2 MB body on an ordinary route of dev gets 413; dev and prod `/health/ready` 200 |
| 2026-12-12 | vps1 | 8bb8d35 | `bootstrap.sh --host hosts/vps1.env --source-sha 8bb8d35...` as root (runbook "Applying a change to a host"), agent after the owner merged #287 (task 011): the new `ssh-gate` (`deploy <env> <sha> <digest>`, a pull request runs with the scripts of `main`), `mark_releases` (the 4 release directories, all commits of `main`, marked with `DEPLOY_FROM`; nothing removed), the edge `site.caddy` of #284 (task 016: proxy timeouts, the `/setup` body rule) reloaded. Applied before the CD deploy of the merge reached the gate. Checked first: deploy state only in `dev/` and `prod/` | agent | the CD deploy of 8bb8d35 passed the new gate: dev runs `...@sha256:e8e7ff3d...`, healthy, digest in `dev/history`; dev and prod `/health/ready` 200; `host/check.sh` all OK except the prod containers without limits (prod still on c6e8706) |

Reconstructed from the project records on 2026-11-13; earlier re-runs of `bootstrap.sh`, if any,
are not known.

Facts about vps1 (2026-11-13): uid 1000 on the host is the account of a game server, so it owns
the `files/` directories by number; it cannot reach them, because `/opt/aap/<env>` is 750 and
owned by `deploy` (uid 1001). `/opt/aap/aap.conf.bak-rename` is a backup made by hand at the
rename on 2026-11-05 and can be deleted.

Known leftovers on vps1: images under the old repository name
(`ghcr.io/chemoday/ai-dev-zoomcamp-week-final`) are not removed by `deploy/cleanup.sh`, which
handles only the current `IMAGE`. Prod still runs one of them (c6e8706, previous 06a52e3), so
they stay until prod runs a release under the new name; then `REMOVE_IMAGES_OF` in the host file
removes them.

#!/usr/bin/env bash
# Backups of one environment (epic E13 R6; docs/DEPLOYMENT.md "Backups"; design docs/BACKLOG.md B-3).
#
#   aap-backup <env> backup | verify | restore [--replace-data] [--from <env>] [<run>] | status | prune
#
# As root on the host; installed as /opt/aap/bin/aap-backup by bootstrap.sh and install.sh, run by
# the timers aap-backup@<env> (every 6 hours) and aap-backup-verify@<env> (daily). Turned on by
# /opt/aap/<env>/backup.env (root, mode 600; KEY=VALUE without quotes): RESTIC_REPOSITORY (one per
# environment), RESTIC_PASSWORD, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, optional
# BACKUP_PING_URL. Its keys never enter the environment of the web application. The tools run as
# containers with limits: pg_dump, pg_restore and psql from the database image of the running
# release, restic pinned below; what depends on the schema comes from the release's image
# (python -m src.app.backup). The host needs Docker, python3, curl, flock and runuser.
#
# A run tags its three snapshots (db, files, config) with run-<time>; the config comes last, so a
# run with all three is complete. verify and restore use the newest complete run, never a dump
# cut off half-way.
#
# Exit codes: 0 done, 1 failed, 2 usage, 3 the backup is incomplete (verify), 4 the restore target
# holds data (pass --replace-data to replace it after a safety snapshot).
set -euo pipefail

RESTIC_IMAGE=restic/restic:0.17.3@sha256:8f5a62b422a2cb1277ea0dd6e826fe1acf649e5b9f02d60e5268d5fd1976255a
LOCAL_DUMP_DAYS=7
VERIFY_READ=5%
# Every tool container is bounded like the app's (docs/DEPLOYMENT.md "Resource limits").
TOOL_LIMITS=(--cpus 1 --memory 1g --pids-limit 200)

usage() {
    echo "usage: aap-backup <env> backup|verify|restore [--replace-data] [--from <env>] [<run>]|status|prune" >&2
    exit 2
}
[[ $# -ge 2 ]] || usage

# shellcheck source=/dev/null
source "${AAP_CONF:-/opt/aap/aap.conf}"  # AAP_ROOT, IMAGE
ENV_NAME=$1
COMMAND=$2
shift 2
[[ "$ENV_NAME" =~ ^[a-z][a-z0-9-]{0,31}$ ]] || usage
case $COMMAND in backup | verify | restore | status | prune) ;; *) usage ;; esac
ENV_DIR="$AAP_ROOT/$ENV_NAME"
BACKUP_ENV="$ENV_DIR/backup.env"
PROJECT="aap-$ENV_NAME"
SOURCE_PROJECT=$PROJECT  # whose snapshots are read: restore --from <env> reads another's
DB_CONTAINER="$PROJECT-db-1"
BACKEND_CONTAINER="$PROJECT-backend-1"
PRIVATE_NETWORK="${PROJECT}_private"
RUN_TAG="run-$(date -u +%Y%m%dT%H%M%SZ)"

log() {
    echo "[aap-backup $ENV_NAME $(date -u +%H:%M:%S)] $*"
    logger -t aap-backup -- "$ENV_NAME: $*" 2> /dev/null || true
}
fail() { log "$*"; exit 1; }

[[ -f "$BACKUP_ENV" ]] || { log "no $BACKUP_ENV: backups are off for $ENV_NAME"; exit 1; }
PING_URL=$(sed -n 's/^BACKUP_PING_URL=//p' "$BACKUP_ENV" | tail -n 1)

# The ping URL is a capability: it goes to curl on stdin, never on a command line.
ping_monitor() {
    [[ -n "$PING_URL" ]] || return 0
    printf 'url = "%s%s"\n' "$PING_URL" "$1" | curl -fsS -m 10 --retry 3 -K - > /dev/null || true
}

# On any exit: the cleanups of the run, and for a scheduled run a failure ping when it failed
# (also when it fails before it starts: a missing release, a missing file).
CLEANUPS=()
PING_RESULT=false
[[ "$COMMAND" == backup || "$COMMAND" == verify ]] && PING_RESULT=true
on_exit() {
    local status=$?
    local step
    for step in "${CLEANUPS[@]}"; do eval "$step" || true; done
    if [[ "$PING_RESULT" == true ]]; then
        if [[ $status -eq 0 ]]; then ping_monitor ""; else ping_monitor /fail; fi
    fi
}
trap on_exit EXIT

# The release that runs now: its image and its database image.
SHA=$(cat "$ENV_DIR/current_sha" 2> /dev/null || true)
[[ -n "$SHA" ]] || fail "$ENV_NAME runs no release yet"
RELEASE_DIR="$AAP_ROOT/releases/$SHA/deploy"
APP_IMAGE="$IMAGE:$SHA"
[[ -f "$RELEASE_DIR/docker-compose.deploy.yml" ]] || fail "the release $SHA is not on this host"
[[ -f "$ENV_DIR/.env" ]] || fail "$ENV_DIR/.env is missing"
DB_IMAGE=$(sed -n 's/^ *image: *\(postgres:.*\)$/\1/p' "$RELEASE_DIR/docker-compose.deploy.yml")
[[ -n "$DB_IMAGE" ]] || fail "no database image in $RELEASE_DIR/docker-compose.deploy.yml"
PGPASSWORD=$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_DIR/.env" | tail -n 1)
export PGPASSWORD  # passed by name (docker run -e PGPASSWORD), never on a command line

mkdir -p "$ENV_DIR/.restic-cache"
RESTIC_MOUNTS=(-v "$ENV_DIR:/src:ro")
restic() {
    docker run --rm -i "${TOOL_LIMITS[@]}" --env-file "$BACKUP_ENV" --hostname "$PROJECT" \
        -v "$ENV_DIR/.restic-cache:/root/.cache/restic" "${RESTIC_MOUNTS[@]}" \
        "$RESTIC_IMAGE" "$@"
}

pg() {  # a tool of the database image on the environment's private network
    docker run --rm -i "${TOOL_LIMITS[@]}" --network "$PRIVATE_NETWORK" -e PGPASSWORD \
        "$DB_IMAGE" "$@"
}

require_database() {
    [[ "$(docker inspect -f '{{.State.Running}}' "$DB_CONTAINER" 2> /dev/null)" == true ]] \
        || fail "the database of $ENV_NAME ($DB_CONTAINER) is not running; deploy the environment"
}

# One backup or restore on the host at a time (B-3: one instance after another); a scheduled run
# waits its turn, status never waits.
lock_host() {
    exec 8> "$AAP_ROOT/.backup.lock"
    flock -w "${BACKUP_LOCK_WAIT:-10800}" 8 || fail "another backup run on this host is still busy"
}

ensure_repository() {
    local status=0
    restic cat config > /dev/null 2>&1 || status=$?
    case $status in
        0) return 0 ;;
        10) log "creating the repository"  # restic: the repository does not exist
            restic init > /dev/null || fail "the repository could not be created" ;;
        *) fail "the repository cannot be reached (restic exit code $status)" ;;
    esac
}

SNAPSHOTS_JSON=""
load_snapshots() {
    SNAPSHOTS_JSON=$(restic snapshots --json --host "$SOURCE_PROJECT") \
        || fail "the repository cannot be reached"
}

# Runs from the snapshots: python3 reads SNAPSHOTS_JSON from stdin. A kind with the prefix
# pre-restore- belongs to a safety run of a restore.
RUNS_PY='
import json, sys
runs = {}
for snap in json.load(sys.stdin) or []:
    tags = snap.get("tags") or []
    run = next((t for t in tags if t.startswith("run-")), None)
    for tag in tags:
        safety = tag.startswith("pre-restore-")
        kind = tag.removeprefix("pre-restore-")
        if run and kind in ("db", "files", "config"):
            entry = runs.setdefault(run, {"safety": safety, "ids": {}, "all": []})
            entry["ids"][kind] = snap["short_id"]
            entry["all"].append(snap["short_id"])
complete = sorted(r for r, e in runs.items() if len(e["ids"]) == 3)
'


DUMP_OPTIONS=()
load_dump_options() {  # from the release; never dump without them (the chat stays out)
    local output
    output=$(docker run --rm "${TOOL_LIMITS[@]}" --entrypoint python "$APP_IMAGE" \
        -m src.app.backup dump-options) || fail "the release did not say what the dump leaves out"
    [[ -n "$output" ]] || fail "the release gave no dump options"
    mapfile -t DUMP_OPTIONS <<< "$output"
}

dump_database() {  # $1: -Z0 for restic (dedup), -Z6 for the local copy
    pg pg_dump -h db -U app -d app -Fc "$1" "${DUMP_OPTIONS[@]}"
}

backup_run() {  # $1: the kind prefix of the tags ("" for a run, "pre-restore-" for safety)
    local prefix=$1
    dump_database -Z0 \
        | restic backup --stdin --stdin-filename db.dump --tag "${prefix}db" --tag "$RUN_TAG" \
            --quiet || fail "the database backup failed"
    local files=(/src/files/blobs)
    [[ -e "$ENV_DIR/files/INSTANCE" ]] && files+=(/src/files/INSTANCE)
    restic backup "${files[@]}" --tag "${prefix}files" --tag "$RUN_TAG" --quiet \
        || fail "the files backup failed"
    local config=(/src/.env)
    [[ -f "$ENV_DIR/settings.env" ]] && config+=(/src/settings.env)
    # Last: its presence marks a complete run.
    restic backup "${config[@]}" --tag "${prefix}config" --tag "$RUN_TAG" --quiet \
        || fail "the config backup failed"
}

do_backup() {
    lock_host
    require_database
    ensure_repository
    load_dump_options
    log "database, files, secrets and settings ($RUN_TAG)"
    backup_run ""
    local_dump
    log "done"
}

# Once a night a compressed dump on the host, kept LOCAL_DUMP_DAYS days: a quick restore without
# the network (B-3).
local_dump() {
    local directory="$ENV_DIR/backups"
    install -d -m 700 "$directory"
    if [[ -z "$(find "$directory" -name 'db-*.dump' -mmin -1200 -print -quit)" ]]; then
        local target
        target="$directory/db-$(date -u +%Y%m%dT%H%M).dump"
        CLEANUPS+=("rm -f '$target.part'")
        dump_database -Z6 > "$target.part" || fail "the local dump failed"
        chmod 600 "$target.part"
        mv "$target.part" "$target"
    fi
    find "$directory" -name 'db-*.dump' -mtime +"$LOCAL_DUMP_DAYS" -delete
}

# The newest complete run that is not a safety run, or the named one (a safety run too):
# "<db> <files> <config> <run>".
select_run() {
    local wanted=${1:-}
    load_snapshots
    python3 -c "$RUNS_PY"'
wanted = sys.argv[1]
chosen = [r for r in complete if r == wanted] if wanted else [
    r for r in complete if not runs[r]["safety"]]
if not chosen:
    sys.exit(1)
run = chosen[-1]
ids = runs[run]["ids"]
print(ids["db"], ids["files"], ids["config"], run)
' "$wanted" <<< "$SNAPSHOTS_JSON"
}

do_verify() {
    BACKUP_LOCK_WAIT=${BACKUP_LOCK_WAIT:-3600} lock_host  # within the unit's 3 hours
    local ids status=0
    ids=$(select_run) || fail "the repository holds no complete backup run yet"
    read -r db_id files_id _ run <<< "$ids"
    local scratch="$PROJECT-verify"
    CLEANUPS+=("docker rm -f '$scratch-db' > /dev/null 2>&1" \
        "docker network rm '$scratch' > /dev/null 2>&1")
    docker rm -f "$scratch-db" > /dev/null 2>&1 || true  # left by an interrupted run
    docker network rm "$scratch" > /dev/null 2>&1 || true
    docker network create --internal "$scratch" > /dev/null
    docker run -d "${TOOL_LIMITS[@]}" --name "$scratch-db" --network "$scratch" \
        --network-alias verify-db -e POSTGRES_PASSWORD=verify -e POSTGRES_USER=app \
        -e POSTGRES_DB=app "$DB_IMAGE" > /dev/null
    local ready=false _
    for _ in $(seq 1 60); do
        if docker exec "$scratch-db" pg_isready -h 127.0.0.1 -U app -d app > /dev/null 2>&1; then
            ready=true
            break
        fi
        sleep 1
    done
    [[ "$ready" == true ]] || fail "the scratch database did not start"
    log "restoring the database of $run into a scratch database"
    restic dump "$db_id" /db.dump \
        | docker exec -i "$scratch-db" pg_restore -h 127.0.0.1 -U app -d app --no-owner \
            --exit-on-error || fail "the database of $run does not restore"
    local listing
    listing=$(mktemp -d)
    CLEANUPS+=("rm -rf '$listing'")
    restic ls "$files_id" > "$listing/files.txt" || fail "the files of $run cannot be listed"
    chmod 755 "$listing" && chmod 644 "$listing/files.txt"
    log "checking it with the release"
    docker run --rm "${TOOL_LIMITS[@]}" --network "$scratch" -v "$listing:/listing:ro" \
        -e DATABASE_URL="postgresql+asyncpg://app:verify@verify-db:5432/app" \
        --entrypoint python "$APP_IMAGE" -m src.app.backup check --files-list /listing/files.txt \
        || status=$?
    case $status in
        0) ;;
        3) log "the backup $run is incomplete"; exit 3 ;;
        *) fail "the check failed (exit code $status)" ;;
    esac
    log "reading back a sample of the repository"
    restic check --read-data-subset="$VERIFY_READ" > /dev/null || fail "the repository check failed"
    log "done"
}

# Data = a user account or a stored file. A fresh installation (install.sh creates the building
# and invites the chairman, but nobody has signed up yet) holds none, so a restore fills it.
target_has_data() {
    local users
    users=$(pg psql -qtAh db -U app -d app -c "SELECT CASE WHEN to_regclass('core_users') IS NULL \
THEN 0 ELSE (SELECT count(*) FROM core_users) END") \
        || fail "the target database cannot be read; nothing was changed"
    [[ "${users//[[:space:]]/}" != "0" ]] && return 0
    [[ -n "$(find "$ENV_DIR/files/blobs" -mindepth 1 -print -quit 2> /dev/null)" ]]
}

merge_env() {  # $1 the backup's .env: its keys win, the target's other keys stay, its db password
    local backup=$1 merged="$ENV_DIR/.env.restored"
    awk -F= -v keep=POSTGRES_PASSWORD '
        FILENAME == ARGV[1] {
            if ($1 != keep && $0 ~ /=/) { if (!($1 in value)) order[++n] = $1; value[$1] = $0 }
            next
        }
        $0 ~ /=/ && ($1 in value) { next }
        { print }
        END { for (i = 1; i <= n; i++) print value[order[i]] }
    ' "$backup" "$ENV_DIR/.env" > "$merged"
    chmod 600 "$merged"
    chown --reference="$ENV_DIR/.env" "$merged" 2> /dev/null || true
    mv "$merged" "$ENV_DIR/.env"
}

do_restore() {
    local replace=false wanted=""
    while [[ $# -gt 0 ]]; do
        case $1 in
            --replace-data) replace=true; shift ;;
            --from)  # the snapshots of another environment of the same repository
                [[ "${2:-}" =~ ^[a-z][a-z0-9-]{0,31}$ ]] || usage
                SOURCE_PROJECT="aap-$2"; shift 2 ;;
            -*) usage ;;
            *) wanted=$1; shift ;;
        esac
    done
    BACKUP_LOCK_WAIT=600 lock_host
    require_database
    local ids
    ids=$(select_run "$wanted") || fail "no complete backup run ${wanted:+named $wanted }to restore"
    read -r db_id files_id config_id run <<< "$ids"
    if target_has_data; then
        if [[ "$replace" != true ]]; then
            log "the target holds data (accounts or files); restore replaces it only with --replace-data"
            exit 4
        fi
        load_dump_options
        log "a safety snapshot of the data about to be replaced ($RUN_TAG, tags pre-restore-*)"
        backup_run "pre-restore-"
    fi
    if docker container inspect "$BACKEND_CONTAINER" > /dev/null 2>&1; then
        log "stopping the backend"
        docker stop "$BACKEND_CONTAINER" > /dev/null || fail "the backend could not be stopped"
    fi
    log "the database of $run"
    pg psql -qh db -U app -d app -v ON_ERROR_STOP=1 \
        -c "DROP SCHEMA public CASCADE" -c "CREATE SCHEMA public" > /dev/null \
        || fail "the target database could not be emptied"
    restic dump "$db_id" /db.dump \
        | pg pg_restore -h db -U app -d app --no-owner --exit-on-error \
        || fail "the database restore failed"
    log "the files of $run"
    find "$ENV_DIR/files/blobs" -mindepth 1 -delete 2> /dev/null || true
    RESTIC_MOUNTS=(-v "$ENV_DIR/files:/src/files")
    restic restore "$files_id" --target / --include /src/files > /dev/null \
        || fail "the files restore failed"
    log "the secrets and the installation id of $run"
    local scratch
    scratch=$(mktemp -d "$ENV_DIR/.restore.XXXXXX")
    CLEANUPS+=("rm -rf '$scratch'")
    RESTIC_MOUNTS=(-v "$scratch:/restore")
    restic restore "$config_id" --target /restore --include /src > /dev/null \
        || fail "the config restore failed"
    RESTIC_MOUNTS=(-v "$ENV_DIR:/src:ro")
    if [[ -f "$scratch/src/.env" ]]; then merge_env "$scratch/src/.env"; fi
    # The installation id travels with the files marker; the settings take it over, the rest of
    # them (host name, IP) belongs to this server.
    local instance_id
    instance_id=$(tr -d '[:space:]' < "$ENV_DIR/files/INSTANCE" 2> /dev/null || true)
    if [[ "$instance_id" =~ ^[a-z0-9][a-z0-9-]{2,63}$ && -f "$ENV_DIR/settings.env" ]]; then
        sed -i "s/^INSTANCE_ID=.*/INSTANCE_ID=$instance_id/" "$ENV_DIR/settings.env"
    fi
    log "starting the release $SHA"
    if id deploy > /dev/null 2>&1; then
        runuser -u deploy -- bash "$RELEASE_DIR/deploy.sh" "$ENV_NAME" "$SHA" --no-rollback \
            || fail "the restored installation did not start"
    else
        bash "$RELEASE_DIR/deploy.sh" "$ENV_NAME" "$SHA" --no-rollback \
            || fail "the restored installation did not start"
    fi
    log "done"
}

do_status() {
    load_snapshots
    python3 -c "$RUNS_PY"'
regular = [r for r in complete if not runs[r]["safety"]]
print(json.dumps({"schema": "backup-status/2", "runs": len(runs),
                  "latest_complete": regular[-1] if regular else None,
                  "complete": [{"run": r, "safety": runs[r]["safety"]} for r in complete[-30:]]}))
' <<< "$SNAPSHOTS_JSON"
}

do_prune() {
    lock_host
    # First the runs that never completed and are older than a day (a run still going is
    # younger), so that the retention below keeps whole runs.
    load_snapshots
    local stale
    stale=$(python3 -c "$RUNS_PY"'
from datetime import datetime, timedelta, timezone
limit = datetime.now(timezone.utc) - timedelta(days=1)
for run, entry in runs.items():
    started = datetime.strptime(run, "run-%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    if len(entry["ids"]) < 3 and started < limit:
        print(*entry["all"])
' <<< "$SNAPSHOTS_JSON") || fail "the runs could not be read"
    if [[ -n "$stale" ]]; then
        log "forgetting incomplete runs"
        # shellcheck disable=SC2086 # snapshot ids, one word each
        restic forget $stale > /dev/null || fail "the incomplete runs could not be forgotten"
    fi
    log "forgetting by the retention of B-3 and pruning (needs a key that may delete)"
    # Grouped by host and paths: each kind (db, files, config) keeps its own history.
    restic forget --host "$PROJECT" --group-by host,paths --keep-within 7d --keep-weekly 4 \
        --keep-monthly 12 --prune
}

case $COMMAND in
    backup) [[ $# -eq 0 ]] || usage; do_backup ;;
    verify) [[ $# -eq 0 ]] || usage; do_verify ;;
    restore) do_restore "$@" ;;
    status) [[ $# -eq 0 ]] || usage; do_status ;;
    prune) [[ $# -eq 0 ]] || usage; do_prune ;;
esac

#!/usr/bin/env bash
# Backups of one environment (epic E13 R6; docs/DEPLOYMENT.md "Backups"; design docs/BACKLOG.md B-3).
#
#   aap-backup <env> backup | verify | restore [--replace-data] [--app-secrets-only] [--from <env>]
#       [<run>] | inspect [--from <env>] [<run>] | export --to <dir> --password-file <file> [--json]
#       [<run>] | status | prune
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
# AAP_BACKUP_ENV names another file than <env>/backup.env (install.sh --restore: the backup handed
# over, read from a file of the operator); AAP_BACKUP_RELEASE names the release whose database
# image inspect uses before the environment runs one.
#
# Exit codes: 0 done, 1 failed, 2 usage, 3 the backup is incomplete (verify), 4 the restore target
# holds data (pass --replace-data to replace it after a safety snapshot), 5 the repository cannot
# be read (unreachable, or a wrong password), 6 no complete run (or the named run is not there),
# 7 the export target exists (a folder not empty, or the password file), 8 not enough free space.
set -euo pipefail

RESTIC_IMAGE=restic/restic:0.17.3@sha256:8f5a62b422a2cb1277ea0dd6e826fe1acf649e5b9f02d60e5268d5fd1976255a
LOCAL_DUMP_DAYS=7
VERIFY_READ=5%
# Every tool container is bounded like the app's (docs/DEPLOYMENT.md "Resource limits").
TOOL_LIMITS=(--cpus 1 --memory 1g --pids-limit 200)

usage() {
    echo "usage: aap-backup <env> backup|verify|restore [--replace-data] [--app-secrets-only] [--from <env>] [<run>]|inspect [--from <env>] [<run>]|export --to <dir> --password-file <file> [--json] [<run>]|status|prune" >&2
    exit 2
}
[[ $# -ge 2 ]] || usage

# shellcheck source=/dev/null
source "${AAP_CONF:-/opt/aap/aap.conf}"  # AAP_ROOT, IMAGE
ENV_NAME=$1
COMMAND=$2
shift 2
[[ "$ENV_NAME" =~ ^[a-z][a-z0-9-]{0,31}$ ]] || usage
case $COMMAND in backup | verify | restore | inspect | export | status | prune) ;; *) usage ;; esac
ENV_DIR="$AAP_ROOT/$ENV_NAME"
BACKUP_ENV=${AAP_BACKUP_ENV:-$ENV_DIR/backup.env}
PROJECT="aap-$ENV_NAME"
SOURCE_PROJECT=$PROJECT  # whose snapshots are read: restore --from <env> reads another's
DB_CONTAINER="$PROJECT-db-1"
BACKEND_CONTAINER="$PROJECT-backend-1"
PRIVATE_NETWORK="${PROJECT}_private"
RUN_TAG="run-$(date -u +%Y%m%dT%H%M%SZ)"

# inspect, and export with --json, keep standard output for their one JSON line.
LOG_FD=1
[[ "$COMMAND" == inspect || ( "$COMMAND" == export && " $* " == *" --json "* ) ]] && LOG_FD=2
log() {
    echo "[aap-backup $ENV_NAME $(date -u +%H:%M:%S)] $*" >&"$LOG_FD"
    logger -t aap-backup -- "$ENV_NAME: $*" 2> /dev/null || true
}
fail() { log "$*"; exit 1; }
fail_with() { local code=$1; shift; log "$*"; exit "$code"; }
EXIT_UNREADABLE=5
EXIT_NO_RUN=6
EXIT_TARGET_EXISTS=7
EXIT_NO_SPACE=8

[[ -f "$BACKUP_ENV" ]] || { log "no $BACKUP_ENV: backups are off for $ENV_NAME"; exit 1; }
# A command that reads the repository only; it needs no running environment of its own.
READ_ONLY=false
case $COMMAND in inspect | export | status) READ_ONLY=true ;; esac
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

# The last digest of a commit in a history ("<time> <sha> <digest>"); the same program in
# deploy.sh, ssh-gate.sh and aap-backup.sh (tests/ops/test_ssh_gate.py checks it).
LAST_DIGEST_AWK='$2 == sha && $3 ~ /^sha256:[0-9a-f]+$/ && length($3) == 71 {d = $3} END {if (d) print d}'

# The release that runs now (or AAP_BACKUP_RELEASE): its image and its database image. A read-only
# command does without one, and without the environment's .env.
SHA=${AAP_BACKUP_RELEASE:-$(cat "$ENV_DIR/current_sha" 2> /dev/null || true)}
RELEASE_DIR="$AAP_ROOT/releases/$SHA/deploy"
# By the digest this environment ran (its history), else that of the release; a release from
# before digests were kept has only its commit tag.
APP_DIGEST=$(awk -v sha="$SHA" "$LAST_DIGEST_AWK" \
    "$ENV_DIR/history" 2> /dev/null || true)
[[ -n "$APP_DIGEST" ]] || APP_DIGEST=$(head -n 1 "$AAP_ROOT/releases/$SHA/IMAGE_DIGEST" 2> /dev/null || true)
if [[ "$APP_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    APP_IMAGE="$IMAGE@$APP_DIGEST"
else
    APP_IMAGE="$IMAGE:$SHA"
fi
DB_IMAGE=""
if [[ -n "$SHA" && -f "$RELEASE_DIR/docker-compose.deploy.yml" ]]; then
    DB_IMAGE=$(sed -n 's/^ *image: *\(postgres:.*\)$/\1/p' "$RELEASE_DIR/docker-compose.deploy.yml")
fi
if [[ "$READ_ONLY" != true ]]; then
    [[ -n "$SHA" ]] || fail "$ENV_NAME runs no release yet"
    [[ -f "$RELEASE_DIR/docker-compose.deploy.yml" ]] || fail "the release $SHA is not on this host"
    [[ -f "$ENV_DIR/.env" ]] || fail "$ENV_DIR/.env is missing"
    [[ -n "$DB_IMAGE" ]] || fail "no database image in $RELEASE_DIR/docker-compose.deploy.yml"
    PGPASSWORD=$(sed -n 's/^POSTGRES_PASSWORD=//p' "$ENV_DIR/.env" | tail -n 1)
    # As deploy.sh reads it: a value in single or double quotes is taken without them.
    if [[ ${#PGPASSWORD} -ge 2 && ( "$PGPASSWORD" == \'*\' || "$PGPASSWORD" == \"*\" ) ]]; then
        PGPASSWORD=${PGPASSWORD:1:-1}
    fi
    export PGPASSWORD  # passed by name (docker run -e PGPASSWORD), never on a command line
fi

# The cache of restic: the environment's own, or a temporary one before the environment exists.
if [[ -d "$ENV_DIR" ]]; then
    RESTIC_CACHE="$ENV_DIR/.restic-cache"
    mkdir -p "$RESTIC_CACHE"
else
    RESTIC_CACHE=$(mktemp -d)
    CLEANUPS+=("rm -rf '$RESTIC_CACHE'")
fi
RESTIC_MOUNTS=()
[[ -d "$ENV_DIR" ]] && RESTIC_MOUNTS=(-v "$ENV_DIR:/src:ro")
# A repository in a local folder (an export handed over) is mounted at its own path.
REPOSITORY_MOUNT=()
LOCAL_REPOSITORY=$(sed -n 's/^RESTIC_REPOSITORY=//p' "$BACKUP_ENV" | tail -n 1 | tr -d '\r')
LOCAL_REPOSITORY=${LOCAL_REPOSITORY#local:}  # restic's own spelling of a folder
if [[ "$LOCAL_REPOSITORY" == /* ]]; then
    [[ -d "$LOCAL_REPOSITORY" ]] \
        || fail_with "$EXIT_UNREADABLE" "the repository $LOCAL_REPOSITORY is not a folder on this host"
    REPOSITORY_MOUNT=(-v "$LOCAL_REPOSITORY:$LOCAL_REPOSITORY")
fi
restic() {
    docker run --rm -i "${TOOL_LIMITS[@]}" --env-file "$BACKUP_ENV" --hostname "$PROJECT" \
        -v "$RESTIC_CACHE:/root/.cache/restic" "${REPOSITORY_MOUNT[@]}" "${RESTIC_MOUNTS[@]}" \
        "$RESTIC_IMAGE" "$@"
}

# Every command that only reads this environment's repository. Without a lock: a storage key that
# may only add objects cannot remove restic's lock files, so each command would leave one, and
# `check`, which wants the repository to itself, would refuse for as long as any is there. What the
# lock kept away is a prune at the same time (docs/DEPLOYMENT.md "Backups").
restic_read() {
    restic --no-lock "$@"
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
    restic_read cat config > /dev/null 2>&1 || status=$?
    case $status in
        0) return 0 ;;
        10) log "creating the repository"  # restic: the repository does not exist
            restic init > /dev/null || fail "the repository could not be created" ;;
        *) fail "the repository cannot be reached (restic exit code $status)" ;;
    esac
}

SNAPSHOTS_JSON=""
load_snapshots() {
    SNAPSHOTS_JSON=$(restic_read snapshots --json --host "$SOURCE_PROJECT") \
        || fail_with "$EXIT_UNREADABLE" "the repository cannot be read (unreachable, or a wrong password)"
}

# Runs from the snapshots: python3 reads SNAPSHOTS_JSON from stdin. A kind with the prefix
# pre-restore- belongs to a safety run of a restore. `misdated`: runs dated more than an hour ahead
# (a wrong clock, or a run that is not ours) or without a readable date. They would pass for the
# newest run, so nothing takes one unless it is named, and prune refuses while one is there.
RUNS_PY='
import json, sys
from datetime import datetime, timedelta, timezone
RUN_FORM = "run-%Y%m%dT%H%M%SZ"
def started(run):
    return datetime.strptime(run, RUN_FORM).replace(tzinfo=timezone.utc)
now = datetime.now(timezone.utc)
def is_misdated(run):
    try:  # only the exact form: runs are put in order as text
        return started(run) > now + timedelta(hours=1) or started(run).strftime(RUN_FORM) != run
    except ValueError:
        return True
runs = {}
for snap in json.load(sys.stdin) or []:
    tags = snap.get("tags") or []
    run = next((t for t in tags if t.startswith("run-")), None)
    for tag in tags:
        safety = tag.startswith("pre-restore-")
        kind = tag.removeprefix("pre-restore-")
        if run and kind in ("db", "files", "config"):
            entry = runs.setdefault(run, {"safety": safety, "ids": {}, "all": [], "summary": {}})
            entry["ids"][kind] = snap["short_id"]
            entry["summary"][kind] = snap.get("summary") or {}
            entry["all"].append(snap["short_id"])
complete = sorted(r for r, e in runs.items() if len(e["ids"]) == 3)
misdated = [ascii(r) for r in sorted(runs) if is_misdated(r)]
# What a command takes when no run is named: the last one of these.
regular = [r for r in complete if not runs[r]["safety"] and not is_misdated(r)]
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
# "<db> <files> <config> <run>". Misdated runs are left out; with "strict" it ends with 3 instead,
# because on a server whose clock is slow they are the newest real ones.
select_run() {  # after load_snapshots, in this shell (its failure is exit code 5)
    local wanted=${1:-} strict=${2:-}
    python3 -c "$RUNS_PY"'
wanted = sys.argv[1]
chosen = [r for r in complete if r == wanted] if wanted else regular
doubtful = [ascii(r) for r in complete if not runs[r]["safety"] and is_misdated(r)]
if doubtful and not wanted:
    print("dated in the future or not at all:", *doubtful, file=sys.stderr)
    print("the newest with a sound date:", regular[-1] if regular else "none", file=sys.stderr)
    if sys.argv[2]:
        sys.exit(3)
if not chosen:
    sys.exit(1)
run = chosen[-1]
ids = runs[run]["ids"]
print(ids["db"], ids["files"], ids["config"], run)
' "$wanted" "$strict" <<< "$SNAPSHOTS_JSON"
}

no_run() {  # $1: the exit code of a strict select_run, $2: what to say when there is no run
    [[ "$1" != 3 ]] || fail "the newest run is not certain (the runs above; is the clock right?): name the run to take"
    fail_with "$EXIT_NO_RUN" "$2"
}

do_verify() {
    BACKUP_LOCK_WAIT=${BACKUP_LOCK_WAIT:-3600} lock_host  # within the unit's 3 hours
    local ids status=0
    load_snapshots
    ids=$(select_run) || fail_with "$EXIT_NO_RUN" "the repository holds no complete backup run yet"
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
    restic_read dump "$db_id" /db.dump \
        | docker exec -i "$scratch-db" pg_restore -h 127.0.0.1 -U app -d app --no-owner \
            --exit-on-error || fail "the database of $run does not restore"
    local listing
    listing=$(mktemp -d)
    CLEANUPS+=("rm -rf '$listing'")
    restic_read ls "$files_id" > "$listing/files.txt" || fail "the files of $run cannot be listed"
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
    restic_read check --read-data-subset="$VERIFY_READ" > /dev/null || fail "the repository check failed"
    log "done"
}

# Data = a user account or a stored file. A fresh installation (install.sh creates the building
# and invites the chairman, but nobody has signed up yet) holds none, so a restore fills it.
target_has_data() {
    local users
    # query_to_xml runs the count only when the table exists: a plain subquery would be planned,
    # and fail, on a database without the table (one not migrated yet).
    users=$(pg psql -qtAh db -U app -d app -c "SELECT CASE WHEN to_regclass('core_users') IS NULL \
THEN 0 ELSE (xpath('/row/c/text()', query_to_xml('SELECT count(*) AS c FROM core_users', false, \
true, '')))[1]::text::int END") \
        || fail "the target database cannot be read; nothing was changed"
    [[ "${users//[[:space:]]/}" != "0" ]] && return 0
    [[ -n "$(find "$ENV_DIR/files/blobs" -mindepth 1 -print -quit 2> /dev/null)" ]]
}

# The secrets of the application itself, which its data depends on (signed sessions, keyed hashes
# of codes and links): the only keys a backup hands to another owner (export, restore
# --app-secrets-only; task 016 of the operator). Everything else is the server's own.
APP_SECRETS="JWT_SECRET_KEY AUTH_HASH_SECRET NOTIFICATIONS_HASH_SECRET"

# $1 the backup's .env: its keys win, the target's other keys stay, its db password always; with
# $2 (a list of names) only those keys of the backup are taken.
merge_env() {
    local backup=$1 only=${2:-} merged="$ENV_DIR/.env.restored"
    awk -F= -v keep=POSTGRES_PASSWORD -v only=" $only " '
        FILENAME == ARGV[1] {
            if (only != "  " && index(only, " " $1 " ") == 0) next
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
    local replace=false wanted="" only=""
    while [[ $# -gt 0 ]]; do
        case $1 in
            --replace-data) replace=true; shift ;;
            --app-secrets-only) only=$APP_SECRETS; shift ;;  # install.sh --restore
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
    load_snapshots
    ids=$(select_run "$wanted" strict) \
        || no_run $? "no complete backup run ${wanted:+named $wanted }to restore"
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
    restic_read dump "$db_id" /db.dump \
        | pg pg_restore -h db -U app -d app --no-owner --exit-on-error \
        || fail "the database restore failed"
    log "the files of $run"
    find "$ENV_DIR/files/blobs" -mindepth 1 -delete 2> /dev/null || true
    RESTIC_MOUNTS=(-v "$ENV_DIR/files:/src/files")
    restic_read restore "$files_id" --target / --include /src/files > /dev/null \
        || fail "the files restore failed"
    log "the secrets and the installation id of $run"
    local scratch
    scratch=$(mktemp -d "$ENV_DIR/.restore.XXXXXX")
    CLEANUPS+=("rm -rf '$scratch'")
    RESTIC_MOUNTS=(-v "$scratch:/restore")
    restic_read restore "$config_id" --target /restore --include /src > /dev/null \
        || fail "the config restore failed"
    RESTIC_MOUNTS=(-v "$ENV_DIR:/src:ro")
    if [[ -f "$scratch/src/.env" ]]; then merge_env "$scratch/src/.env" "$only"; fi
    # The installation id travels with the files marker; the settings take it over, the rest of
    # them (host name, IP) belongs to this server.
    local instance_id
    instance_id=$(tr -d '[:space:]' < "$ENV_DIR/files/INSTANCE" 2> /dev/null || true)
    if [[ "$instance_id" =~ ^[a-z0-9][a-z0-9-]{2,63}$ && -f "$ENV_DIR/settings.env" ]]; then
        sed -i "s/^INSTANCE_ID=.*/INSTANCE_ID=$instance_id/" "$ENV_DIR/settings.env"
    fi
    log "starting the release $SHA"
    local digest=""  # the image the environment ran, as for a rollback
    [[ "$APP_IMAGE" == *@* ]] && digest=${APP_IMAGE#*@}
    if id deploy > /dev/null 2>&1; then
        runuser -u deploy -- env AAP_IMAGE_DIGEST="$digest" \
            bash "$RELEASE_DIR/deploy.sh" "$ENV_NAME" "$SHA" --no-rollback \
            || fail "the restored installation did not start"
    else
        AAP_IMAGE_DIGEST=$digest bash "$RELEASE_DIR/deploy.sh" "$ENV_NAME" "$SHA" --no-rollback \
            || fail "the restored installation did not start"
    fi
    log "done"
}

# The migration head of a run, from its dump (pg_restore of the database image writes the rows of
# alembic_version as text); empty without a database image or when the dump has none. pg_restore
# stops reading once it has the table, so the container drains the rest of the dump, and the head
# comes from the output, never from the status of the pipe.
migrations_head() {  # $1: the db snapshot
    [[ -n "$DB_IMAGE" ]] || return 0
    { restic_read dump "$1" /db.dump || true; } \
        | docker run --rm -i "${TOOL_LIMITS[@]}" --network none --entrypoint sh "$DB_IMAGE" \
            -c 'pg_restore -f - --data-only -t alembic_version 2> /dev/null; cat > /dev/null' \
        | awk '/^COPY .*alembic_version/ { copy = 1; next }
               copy && /^\\\./ { copy = 0 }
               copy && head == "" { head = $0 }
               END { print head }' || true
}

do_inspect() {
    local wanted=""
    while [[ $# -gt 0 ]]; do
        case $1 in
            --from)
                [[ "${2:-}" =~ ^[a-z][a-z0-9-]{0,31}$ ]] || usage
                SOURCE_PROJECT="aap-$2"; shift 2 ;;
            -*) usage ;;
            *) wanted=$1; shift ;;
        esac
    done
    load_snapshots
    local ids db_id config_id run head country
    ids=$(select_run "$wanted" strict) \
        || no_run $? "no complete backup run ${wanted:+named $wanted }in the repository"
    read -r db_id _ config_id run <<< "$ids"
    head=$(migrations_head "$db_id")
    # The country of the installation (a plain setting, EXPORT_SETTINGS), when the run has it.
    country=$(restic_read dump "$config_id" /src/settings.env 2> /dev/null \
        | sed -n 's/^COUNTRY=\([A-Z][A-Z]\)$/\1/p' | tail -n 1) || country=""
    python3 -c '
import json, sys
print(json.dumps({"schema": "backup-inspect/1", "run": sys.argv[1],
                  "migrations_head": sys.argv[2] or None, "country": sys.argv[3] or None}))
' "$run" "$head" "$country"
}

# A clean copy of one run for its owner (task 016 of the operator: an association that leaves the
# hosting): a new restic repository in <dir> with a new password, the database, the files and a
# config of only the application's secrets (APP_SECRETS) and the plain settings EXPORT_SETTINGS.
# It only reads this environment's repository, so the storage key of the backups is enough, and
# needs neither the stack nor the database. Its snapshots carry the host name aap-site, the name of
# an association's own installation, so install.sh --restore needs no --from.
EXPORT_SETTINGS="COUNTRY"
EXPORT_HOST=aap-site
SAFE_PATH='^/[A-Za-z0-9._/-]+$'  # the paths of an export: no quotes, spaces or globs

# What an export made, removed by on_exit unless it finished (EXPORT_KEPT).
EXPORT_TARGET="" EXPORT_PASSWORD="" EXPORT_SCRATCH="" EXPORT_SRC=""
EXPORT_MADE_TARGET=false EXPORT_MADE_PASSWORD=false EXPORT_MADE_PARENT="" EXPORT_KEPT=false
export_cleanup() {
    [[ -z "$EXPORT_SCRATCH" ]] || rm -rf "$EXPORT_SCRATCH"
    [[ "$EXPORT_KEPT" != true ]] || return 0
    [[ "$EXPORT_MADE_PASSWORD" != true ]] || rm -f "$EXPORT_PASSWORD"
    [[ -n "$EXPORT_TARGET" && -d "$EXPORT_TARGET" ]] || return 0
    if [[ "$EXPORT_MADE_TARGET" == true ]]; then
        rm -rf "$EXPORT_TARGET"
    else
        find "$EXPORT_TARGET" -mindepth 1 -delete
    fi
    [[ -z "$EXPORT_MADE_PARENT" ]] || rmdir "$EXPORT_MADE_PARENT" 2> /dev/null || true
}

exported() {  # restic on the export's repository; EXPORT_SRC (if set) mounted at /src
    local src_mount=()
    [[ -n "$EXPORT_SRC" ]] && src_mount=(-v "$EXPORT_SRC:/src:ro")
    docker run --rm -i "${TOOL_LIMITS[@]}" --hostname "$EXPORT_HOST" \
        -e RESTIC_REPOSITORY=/export -e RESTIC_PASSWORD_FILE=/password \
        -v "$EXPORT_TARGET:/export" -v "$EXPORT_PASSWORD:/password:ro" \
        -v "$RESTIC_CACHE:/root/.cache/restic" "${src_mount[@]}" "$RESTIC_IMAGE" "$@"
}

restore_size() {  # $1: a snapshot -> its size restored, in bytes
    restic_read stats --json --mode restore-size "$1" \
        | python3 -c 'import json, sys; print(json.load(sys.stdin)["total_size"])'
}

# The listed keys of a KEY=VALUE file into another; prints the names it found.
keep_keys() {  # <from> <to> <names>
    local name found=""
    : > "$2"
    for name in $3; do
        if grep -q "^$name=" "$1" 2> /dev/null; then
            grep "^$name=" "$1" | tail -n 1 >> "$2"
            found+="$name "
        fi
    done
    printf '%s' "$found"
}

# Only the application's secrets and the plain settings of a run's config, as the config snapshot
# of the export; sets CARRIED_ENV and CARRIED_SETTINGS.
CARRIED_ENV="" CARRIED_SETTINGS=""
export_config() {  # $1: the config snapshot, $2: the run
    install -d -m 700 "$EXPORT_SCRATCH/config" "$EXPORT_SCRATCH/clean"
    RESTIC_MOUNTS=(-v "$EXPORT_SCRATCH/config:/restore")
    restic_read restore "$1" --target /restore --include /src > /dev/null \
        || fail "the config could not be read"
    local old_umask
    old_umask=$(umask)
    umask 077  # the secrets stay private in the export too
    CARRIED_ENV=$(keep_keys "$EXPORT_SCRATCH/config/src/.env" "$EXPORT_SCRATCH/clean/.env" \
        "$APP_SECRETS")
    umask "$old_umask"
    local config=(/src/.env)
    if [[ -f "$EXPORT_SCRATCH/config/src/settings.env" ]]; then
        CARRIED_SETTINGS=$(keep_keys "$EXPORT_SCRATCH/config/src/settings.env" \
            "$EXPORT_SCRATCH/clean/settings.env" "$EXPORT_SETTINGS")
        chmod 644 "$EXPORT_SCRATCH/clean/settings.env"
        config+=(/src/settings.env)
    fi
    rm -rf "$EXPORT_SCRATCH/config"
    # Last: its presence marks the run complete, as in a backup.
    EXPORT_SRC="$EXPORT_SCRATCH/clean" exported backup "${config[@]}" --host "$EXPORT_HOST" \
        --tag config --tag "$2" --quiet || fail "the config could not be exported"
    rm -rf "$EXPORT_SCRATCH/clean"
}

do_export() {
    local json=false wanted=""
    while [[ $# -gt 0 ]]; do
        case $1 in
            --to) EXPORT_TARGET=${2:-}; shift 2 || usage ;;
            --password-file) EXPORT_PASSWORD=${2:-}; shift 2 || usage ;;
            --json) json=true; shift ;;
            -*) usage ;;
            *) wanted=$1; shift ;;
        esac
    done
    [[ "$EXPORT_TARGET" =~ $SAFE_PATH && "$EXPORT_PASSWORD" =~ $SAFE_PATH ]] || usage
    # One spelling of each path (no trailing slash, no . or //), so the checks below hold.
    EXPORT_TARGET=$(realpath -m -- "$EXPORT_TARGET")
    EXPORT_PASSWORD=$(realpath -m -- "$EXPORT_PASSWORD")
    # The password never travels with the folder it opens.
    [[ "$EXPORT_PASSWORD/" != "$EXPORT_TARGET/"* ]] || usage
    [[ ! -L "$EXPORT_TARGET" ]] || fail_with "$EXIT_TARGET_EXISTS" "$EXPORT_TARGET is a link"
    if [[ -e "$EXPORT_TARGET" && ! -d "$EXPORT_TARGET" ]] \
        || [[ -n "$(find "$EXPORT_TARGET" -mindepth 1 -print -quit 2> /dev/null)" ]]; then
        fail_with "$EXIT_TARGET_EXISTS" "$EXPORT_TARGET exists and is not an empty folder"
    fi
    [[ ! -e "$EXPORT_PASSWORD" ]] || fail_with "$EXIT_TARGET_EXISTS" "$EXPORT_PASSWORD exists"
    load_snapshots
    local ids db_id files_id config_id run
    ids=$(select_run "$wanted" strict) \
        || no_run $? "no complete backup run ${wanted:+named $wanted }to export"
    read -r db_id files_id config_id run <<< "$ids"

    local db_bytes files_bytes parent free needed
    db_bytes=$(restore_size "$db_id") || fail "the size of $run cannot be read"
    files_bytes=$(restore_size "$files_id") || fail "the size of $run cannot be read"
    parent=$(dirname "$EXPORT_TARGET")
    CLEANUPS+=(export_cleanup)
    if [[ ! -d "$parent" ]]; then
        install -d -m 700 "$parent" || fail "the folder $parent cannot be made"
        EXPORT_MADE_PARENT=$parent  # removed again on failure, when it is empty
    fi
    # The files pass through a temporary folder next to the target, so they count twice.
    free=$(df --output=avail -B1 "$parent" | tail -n 1 | tr -d '[:space:]')
    needed=$(( (db_bytes + 2 * files_bytes) * 11 / 10 ))
    (( free >= needed )) || fail_with "$EXIT_NO_SPACE" \
        "not enough free space in $parent: $needed bytes needed, $free free"

    # From here on a failure removes what the export made.
    [[ -e "$EXPORT_TARGET" ]] || EXPORT_MADE_TARGET=true
    install -d -m 700 "$EXPORT_TARGET"
    ( umask 077; set -o noclobber; head -c 32 /dev/urandom | base64 | tr -d '/+=\n' \
        > "$EXPORT_PASSWORD" ) || fail "$EXPORT_PASSWORD could not be written"
    EXPORT_MADE_PASSWORD=true
    EXPORT_SCRATCH=$(mktemp -d "$parent/.aap-export.XXXXXX")
    log "a new repository in $EXPORT_TARGET"
    exported init > /dev/null || fail "the new repository could not be created"
    log "the database of $run"
    restic_read dump "$db_id" /db.dump \
        | exported backup --stdin --stdin-filename db.dump --host "$EXPORT_HOST" \
            --tag db --tag "$run" --quiet || fail "the database could not be exported"
    log "the files of $run"
    install -d -m 700 "$EXPORT_SCRATCH/files"
    RESTIC_MOUNTS=(-v "$EXPORT_SCRATCH/files:/restore")
    restic_read restore "$files_id" --target /restore --include /src/files > /dev/null \
        || fail "the files could not be read"
    local paths=(/src/files/blobs)
    [[ -e "$EXPORT_SCRATCH/files/src/files/INSTANCE" ]] && paths+=(/src/files/INSTANCE)
    mkdir -p "$EXPORT_SCRATCH/files/src/files/blobs"
    EXPORT_SRC="$EXPORT_SCRATCH/files/src" exported backup "${paths[@]}" --host "$EXPORT_HOST" \
        --tag files --tag "$run" --quiet || fail "the files could not be exported"
    rm -rf "$EXPORT_SCRATCH/files"
    log "the application's secrets and the plain settings of $run"
    export_config "$config_id" "$run"

    local head snapshots
    head=$(migrations_head "$db_id")
    snapshots=$(exported snapshots --json) || fail "the new repository cannot be read"
    python3 -c '
import json, sys
snaps = json.loads(sys.argv[1])
ids = {}
for snap in snaps:
    for tag in snap.get("tags") or []:
        if tag in ("db", "files", "config"):
            ids[tag] = snap["short_id"]
db_bytes, files_bytes = int(sys.argv[4]), int(sys.argv[5])
report = {
    "schema": "backup-export/1", "run": sys.argv[2], "repository": sys.argv[3],
    "snapshots": ids,
    "sizes": {"db_bytes": db_bytes, "files_bytes": files_bytes,
              "total_bytes": db_bytes + files_bytes},
    "carried": {"env": sys.argv[6].split(), "settings": sys.argv[7].split()},
    "migrations_head": sys.argv[8] or None,
}
if sys.argv[9] == "true":
    print(json.dumps(report))
else:
    print("exported %s to %s (%d bytes); the password is in the file you named"
          % (report["run"], report["repository"], db_bytes + files_bytes))
' "$snapshots" "$run" "$EXPORT_TARGET" "$db_bytes" "$files_bytes" "$CARRIED_ENV" \
        "$CARRIED_SETTINGS" "$head" "$json" || fail "the report could not be written"
    EXPORT_KEPT=true
}

# The sizes come with the snapshots (the summary restic writes since 0.17), so they cost nothing.
do_status() {
    load_snapshots
    python3 -c "$RUNS_PY"'
def sizes(run):
    db, files = runs[run]["summary"]["db"], runs[run]["summary"]["files"]
    return {"db_bytes": db.get("total_bytes_processed"),
            "files_bytes": files.get("total_bytes_processed"),
            "files_count": files.get("total_files_processed")}
print(json.dumps({"schema": "backup-status/2", "runs": len(runs),
                  "latest_complete": regular[-1] if regular else None,
                  "complete": [{"run": r, "safety": runs[r]["safety"], **sizes(r)}
                               for r in complete[-30:]]}))
' <<< "$SNAPSHOTS_JSON"
}

# The retention of B-3, by whole runs (the time of a run is that of its tag, in UTC): every run
# within 7 days of the newest complete one, and the newest run of each of the last 4 weeks and of
# the last 12 months that have one. restic's own --keep-* would judge db, files and config each on
# its own, and the three snapshots of a run taken across midnight would fall into two weeks.
# A misdated run would make every other one look old, so then nothing is forgotten: this program
# ends with 3 and names them, and prune with 1.
RETENTION_PY='
if misdated:
    print(*misdated)
    sys.exit(3)
keep = set()
if complete:
    newest = started(complete[-1])
    keep = {run for run in complete if started(run) >= newest - timedelta(days=7)}
    weeks, months = {}, {}
    for run in reversed(complete):
        week, month = started(run).isocalendar()[:2], (started(run).year, started(run).month)
        if week not in weeks and len(weeks) < 4:
            weeks[week] = run
        if month not in months and len(months) < 12:
            months[month] = run
    keep |= set(weeks.values()) | set(months.values())
for run, entry in runs.items():
    # A run that never completed is forgotten once it is older than a day (a run still going is
    # younger); a complete one once the retention keeps it no longer.
    if run in complete and run not in keep:
        print(*entry["all"])
    elif run not in complete and started(run) < now - timedelta(days=1):
        print(*entry["all"])
'

do_prune() {
    lock_host
    load_snapshots
    local forget status=0
    forget=$(python3 -c "$RUNS_PY$RETENTION_PY" <<< "$SNAPSHOTS_JSON") || status=$?
    case $status in
        0) ;;
        3) fail "nothing was pruned: runs dated in the future or not at all: $forget (docs/DEPLOYMENT.md \"Backups\")" ;;
        *) fail "the runs could not be read" ;;
    esac
    if [[ -n "$forget" ]]; then
        log "forgetting the runs the retention of B-3 keeps no longer, and incomplete ones"
        # shellcheck disable=SC2086 # snapshot ids, one word each
        restic forget $forget > /dev/null || fail "the runs could not be forgotten"
    fi
    log "pruning (needs a key that may delete)"
    restic prune
}

case $COMMAND in
    backup) [[ $# -eq 0 ]] || usage; do_backup ;;
    verify) [[ $# -eq 0 ]] || usage; do_verify ;;
    restore) do_restore "$@" ;;
    inspect) do_inspect "$@" ;;
    export) do_export "$@" ;;
    status) [[ $# -eq 0 ]] || usage; do_status ;;
    prune) [[ $# -eq 0 ]] || usage; do_prune ;;
esac

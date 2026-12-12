#!/usr/bin/env bash
# Deploy one commit's image to one environment, with an automatic rollback on a failed health check.
#
#   deploy.sh <dev|prod> <sha> [--no-rollback]
#
# Runs as the "deploy" user from /opt/aap/releases/<sha>/deploy/ (placed by ssh-gate.sh or
# install.sh). The image runs by its digest, which the one who placed the release wrote into
# /opt/aap/releases/<sha>/IMAGE_DIGEST, or which a rollback or a restore passes in
# AAP_IMAGE_DIGEST: never by its tag, which can be moved (docs/CONTRACT.md section 1). State per environment lives in /opt/aap/<env>/: .env (secrets), secrets/ (written
# from .env), current_sha, previous_sha, history ("<time> <sha> <digest>" per healthy deploy).
set -euo pipefail

# shellcheck source=/dev/null
source "${AAP_CONF:-/opt/aap/aap.conf}"  # AAP_ROOT, IMAGE; optional MIGRATION_TIMEOUT_SECONDS

ENV_NAME=$1
SHA=$2
MODE=${3:-}
ENV_DIR="$AAP_ROOT/$ENV_NAME"
RELEASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# docker compose stats the working directory; never depend on where the caller happened to be.
cd "$RELEASE_DIR"

# The last digest of a commit in a history ("<time> <sha> <digest>"); the same program in
# deploy.sh, ssh-gate.sh and aap-backup.sh (tests/ops/test_ssh_gate.py checks it).
LAST_DIGEST_AWK='$2 == sha && $3 ~ /^sha256:[0-9a-f]+$/ && length($3) == 71 {d = $3} END {if (d) print d}'

log() { echo "[deploy $ENV_NAME $(date -u +%H:%M:%S)] $*"; }

# A rollback passes the digest this environment ran (its history): IMAGE_DIGEST of the release is
# that of the newest deploy of the commit to any environment.
DIGEST=${AAP_IMAGE_DIGEST:-$(head -n 1 "$AAP_ROOT/releases/$SHA/IMAGE_DIGEST" 2> /dev/null || true)}
if [[ ! "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    log "no image digest for $SHA (${AAP_IMAGE_DIGEST:+AAP_IMAGE_DIGEST, }$AAP_ROOT/releases/$SHA/IMAGE_DIGEST); nothing started"
    exit 1
fi
export IMAGE_REF="$IMAGE@$DIGEST"
export APP_ENV="$ENV_NAME"
export AAP_ROOT
# Settings of the environment (docs/DEPLOYMENT.md "Demo mode and the installation marker"): demo
# mode, the seed, uploads in demo, the plugins and the INSTANCE_ID. Not secrets. On the project's
# VPS they come with the release; an association's own VPS keeps them in $ENV_DIR/settings.env,
# written by install/install.sh ("The simple install"). The compose file passes them on and
# defaults to a real installation without them.
SETTINGS_FILE="$ENV_DIR/settings.env"
[[ -f "$SETTINGS_FILE" ]] || SETTINGS_FILE="$RELEASE_DIR/environments/$ENV_NAME.env"
[[ -f "$SETTINGS_FILE" ]] || { log "no settings for $ENV_NAME: $SETTINGS_FILE is missing"; exit 2; }
set -a
# shellcheck source=/dev/null
source "$SETTINGS_FILE"
set +a

COMPOSE=(docker compose -p "aap-$ENV_NAME" -f "$RELEASE_DIR/docker-compose.deploy.yml"
    --env-file "$ENV_DIR/.env")
compose() { "${COMPOSE[@]}" "$@"; }

# The local tag <commit> keeps the image known by its commit: cleanup.sh removes images by it, the
# backups run it, and an image with no tag at all would be taken by `docker image prune`.
pull_image() {
    if docker image inspect "$IMAGE_REF" > /dev/null 2>&1; then
        log "image $IMAGE_REF already present"
        docker tag "$IMAGE_REF" "$IMAGE:$SHA"
        return 0
    fi
    log "pulling $IMAGE_REF"
    if [[ -n "${GHCR_TOKEN:-}" ]]; then
        # Throwaway docker config: the short-lived CI token is never stored on the server.
        local docker_config status=0
        docker_config=$(mktemp -d)
        {
            printf '%s\n' "$GHCR_TOKEN" | DOCKER_CONFIG=$docker_config \
                docker login ghcr.io -u github-actions --password-stdin > /dev/null &&
                DOCKER_CONFIG=$docker_config docker pull --quiet "$IMAGE_REF"
        } || status=$?
        rm -rf "$docker_config"
        [[ $status -eq 0 ]] || return "$status"
    else
        docker pull --quiet "$IMAGE_REF"
    fi
    docker tag "$IMAGE_REF" "$IMAGE:$SHA"
}

previous=$(cat "$ENV_DIR/current_sha" 2>/dev/null || true)

# A shared lock while this deploy pulls and starts its image: cleanup.sh (run by a deploy of the
# other environment) removes nothing while any deploy holds it.
exec 9> "$AAP_ROOT/releases/.deploy.lock"
flock -s 9

pull_image

# The environment's own edge network (epic E17, H1). bootstrap.sh and install.sh create it and the
# edge proxy joins it from its layout file; until they run again after this change, the deploy
# creates the network and attaches a running edge proxy itself, so the site stays reachable.
EDGE_NETWORK="aap-edge-$ENV_NAME"
EDGE_PROXY=aap-edge-caddy-1  # service "caddy" of the edge Compose project "aap-edge"
docker network inspect "$EDGE_NETWORK" > /dev/null 2>&1 || docker network create "$EDGE_NETWORK" > /dev/null
# The container's own list of networks also covers a stopped edge proxy.
if edge_networks=$(docker container inspect "$EDGE_PROXY" \
    --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}' 2> /dev/null) \
    && [[ " $edge_networks " != *" $EDGE_NETWORK "* ]]; then
    log "attaching the edge proxy to $EDGE_NETWORK"
    docker network connect "$EDGE_NETWORK" "$EDGE_PROXY"
fi

# The secrets as files for Compose secrets (epic E17 H7): .env stays the one place they are kept;
# each is written into $ENV_DIR/secrets/<NAME> before every start, never passed as a variable.
# .env holds KEY=value lines; a value in single or double quotes is taken without them (the
# SMTP password of install.sh is quoted). Compose does not notice a changed secret file, so a
# hash of the contents goes into a label of the backend: a change recreates it.
REQUIRED_SECRETS=(POSTGRES_PASSWORD JWT_SECRET_KEY AUTH_HASH_SECRET)
OPTIONAL_SECRETS=(NOTIFICATIONS_HASH_SECRET SMTP_PASSWORD HEALTH_TOKEN AI_GOOGLE_API_KEY
    AI_GOOGLE_VERTEX_CREDENTIALS_B64)
secret_value() {
    local value
    value=$(sed -n "s/^$1=//p" "$ENV_DIR/.env" | tail -n 1)
    if [[ ${#value} -ge 2 && ( "$value" == \'*\' || "$value" == \"*\" ) ]]; then
        value=${value:1:-1}
    fi
    printf '%s' "$value"
}
write_secrets() {
    local directory="$ENV_DIR/secrets" name
    [[ -f "$ENV_DIR/.env" ]] || { log "no $ENV_DIR/.env with the secrets; nothing started"; exit 1; }
    for name in "${REQUIRED_SECRETS[@]}"; do
        [[ -n "$(secret_value "$name")" ]] \
            || { log "$name is missing in $ENV_DIR/.env; nothing started"; exit 1; }
    done
    install -d -m 755 "$directory"
    for name in "${REQUIRED_SECRETS[@]}" "${OPTIONAL_SECRETS[@]}"; do
        rm -f "$directory/$name.new"  # left read-only by an interrupted deploy
        secret_value "$name" > "$directory/$name.new"
        chmod 444 "$directory/$name.new"
        mv "$directory/$name.new" "$directory/$name"
    done
    # One name and hash per line: a change of any file changes the label of the backend.
    AAP_SECRETS_REVISION=$(cd "$directory" \
        && sha256sum "${REQUIRED_SECRETS[@]}" "${OPTIONAL_SECRETS[@]}" | sha256sum | cut -c1-16)
    export AAP_SECRETS_REVISION
}
write_secrets

# The migration of the new image first, in a one-off container, while the running release keeps
# serving (epic E17 H6; docs/DEPLOYMENT.md "Rollback"). It checks the installation marker before
# any migration. When it fails, nothing else changes: no rollback is needed and none runs.
log "migrating with $SHA (the running release keeps serving)"
if ! compose up -d --wait --wait-timeout 180 db; then
    log "the database did not start; deploy of $SHA stopped"
    exit 1
fi
MIGRATION_CONTAINER="aap-$ENV_NAME-migrate"
# Left by an interrupted deploy. One deploy per environment at a time: CI's concurrency group;
# install/update.sh by hand is not run next to it (docs/DEPLOYMENT.md "Rollback").
docker rm -f "$MIGRATION_CONTAINER" > /dev/null 2>&1 || true
migrate_status=0
timeout -k 30 "${MIGRATION_TIMEOUT_SECONDS:-900}" "${COMPOSE[@]}" run --rm --no-deps -T \
    --name "$MIGRATION_CONTAINER" --entrypoint python backend -m src.core.startup migrate \
    || migrate_status=$?
if [[ $migrate_status -ne 0 ]]; then
    case $migrate_status in
        10) log "the installation marker refused this database or these settings; nothing started" ;;
        11) log "a migration failed (a lock held too long, or an error); the database is unchanged" ;;
        12) log "the database cannot be reached" ;;
        124 | 137)
            log "the migration took longer than ${MIGRATION_TIMEOUT_SECONDS:-900} s, or was killed; stopping it"
            docker rm -f "$MIGRATION_CONTAINER" > /dev/null 2>&1 || true
            # The server would finish the statement and keep its locks: end it there too.
            compose exec -T db psql -qtU app -d app -c "SELECT pg_terminate_backend(pid) FROM \
pg_stat_activity WHERE application_name = 'aap-migrate'" > /dev/null || true
            ;;
        *) log "the migration step failed (exit code $migrate_status)" ;;
    esac
    log "deploy of $SHA stopped; $ENV_NAME still runs ${previous:-nothing}"
    exit 1
fi

log "starting $SHA (previous: ${previous:-none})"

# The state files are replaced whole: written beside, then renamed. A file emptied by a full disk
# would make the live release unknown to the clean-up (deploy/releases.sh), which then removes
# nothing; a release whose state could not be written at all is still live by its containers.
write_state() {  # <file> <commit>
    if ! { printf '%s\n' "$2" > "$1.new" && mv -f "$1.new" "$1"; }; then
        log "$SHA RUNS, but $1 could not be written (a full disk?): fix it before the next deploy"
        exit 1
    fi
}

# --wait blocks until every service reports healthy; the backend healthcheck hits /health/ready.
if compose up -d --remove-orphans --wait --wait-timeout 180; then
    if [[ -n "$previous" && "$previous" != "$SHA" ]]; then
        write_state "$ENV_DIR/previous_sha" "$previous"
    fi
    write_state "$ENV_DIR/current_sha" "$SHA"
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $SHA $DIGEST" >> "$ENV_DIR/history"
    log "healthy: $ENV_NAME now runs $SHA"
    flock -u 9
    bash "$RELEASE_DIR/cleanup.sh" || log "cleanup failed (the deploy itself succeeded)"
    exit 0
fi

log "health check FAILED for $SHA; recent backend logs:"
compose logs --tail 40 backend || true

if [[ "$MODE" != "--no-rollback" && -n "$previous" && "$previous" != "$SHA" ]]; then
    log "rolling back to $previous"
    ran=$(awk -v sha="$previous" "$LAST_DIGEST_AWK" \
        "$ENV_DIR/history" 2> /dev/null || true)
    if AAP_IMAGE_DIGEST=$ran bash "$AAP_ROOT/releases/$previous/deploy/deploy.sh" "$ENV_NAME" "$previous" --no-rollback; then
        log "rollback to $previous succeeded"
    else
        log "rollback to $previous FAILED as well; manual intervention needed"
    fi
else
    log "no previous release to roll back to"
fi
exit 1

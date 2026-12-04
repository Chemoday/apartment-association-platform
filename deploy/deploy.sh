#!/usr/bin/env bash
# Deploy one commit's image to one environment, with an automatic rollback on a failed health check.
#
#   deploy.sh <dev|prod> <sha> [--no-rollback]
#
# Runs as the "deploy" user from /opt/aap/releases/<sha>/deploy/ (fetched by ssh-gate.sh).
# State per environment lives in /opt/aap/<env>/: .env (secrets), current_sha, previous_sha, history.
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

log() { echo "[deploy $ENV_NAME $(date -u +%H:%M:%S)] $*"; }

export IMAGE_REF="$IMAGE:$SHA"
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

pull_image() {
    if docker image inspect "$IMAGE_REF" > /dev/null 2>&1; then
        log "image $IMAGE_REF already present"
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
        return "$status"
    else
        docker pull --quiet "$IMAGE_REF"
    fi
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

# --wait blocks until every service reports healthy; the backend healthcheck hits /health/ready.
if compose up -d --remove-orphans --wait --wait-timeout 180; then
    if [[ -n "$previous" && "$previous" != "$SHA" ]]; then
        echo "$previous" > "$ENV_DIR/previous_sha"
    fi
    echo "$SHA" > "$ENV_DIR/current_sha"
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $SHA" >> "$ENV_DIR/history"
    log "healthy: $ENV_NAME now runs $SHA"
    flock -u 9
    bash "$RELEASE_DIR/cleanup.sh" || log "cleanup failed (the deploy itself succeeded)"
    exit 0
fi

log "health check FAILED for $SHA; recent backend logs:"
compose logs --tail 40 backend || true

if [[ "$MODE" != "--no-rollback" && -n "$previous" && "$previous" != "$SHA" ]]; then
    log "rolling back to $previous"
    if bash "$AAP_ROOT/releases/$previous/deploy/deploy.sh" "$ENV_NAME" "$previous" --no-rollback; then
        log "rollback to $previous succeeded"
    else
        log "rollback to $previous FAILED as well; manual intervention needed"
    fi
else
    log "no previous release to roll back to"
fi
exit 1

#!/usr/bin/env bash
# Idempotent VPS setup. Run as root from a copy of the deploy/ directory of a commit on main:
#
#   bash bootstrap.sh --host hosts/<name>.env [--source-sha <commit>]
#
# The host file (required) holds the parameters of that VPS without secrets (docs/DEPLOYMENT.md,
# "Host configuration as code"); a run without it could, for example, move the edge proxy onto a
# port that another service of the host uses. On the first run, also pass the public half of the
# CI key: DEPLOY_PUBKEY_FILE=./ci_deploy.pub.
#
# Creates the "deploy" user (CI key pinned to ssh-gate), /opt/aap layout, per-environment
# secrets, the edge Docker networks (one per environment), the Caddy edge proxy and the disk check timer;
# applies the host-wide settings the host file asks for. Re-running it is safe: existing secrets,
# deploy state and certificates are kept. Every run is recorded in /opt/aap/host-history.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST_FILE=""
SOURCE_SHA=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --host) HOST_FILE=${2:?--host needs a file}; shift 2 ;;
        --source-sha) SOURCE_SHA=${2:?--source-sha needs a commit}; shift 2 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ -n "$HOST_FILE" ]] || { echo "usage: bootstrap.sh --host hosts/<name>.env [--source-sha <commit>]" >&2; exit 2; }
# shellcheck source=/dev/null
source "$HOST_FILE"
: "${PUBLIC_IP:?PUBLIC_IP is required in the host file}"
: "${HTTPS_PORT:?HTTPS_PORT is required in the host file}"
DISK_BUDGET_GB=${DISK_BUDGET_GB:-40}
HOST_SWAP_SIZE=${HOST_SWAP_SIZE:-}
HOST_JOURNAL_MAX=${HOST_JOURNAL_MAX:-}
REMOVE_IMAGES_OF=${REMOVE_IMAGES_OF:-}
# The backend runs as uid 1000 in its image (Dockerfile); it owns the files directory (E11).
APP_UID=1000
REPO=${REPO:-Chemoday/apartment-association-platform}
AAP_ROOT=/opt/aap
DASHED_IP=${PUBLIC_IP//./-}
PROD_HOST="${DASHED_IP}.sslip.io"
DEV_HOST="dev.${DASHED_IP}.sslip.io"
IMAGE="ghcr.io/${REPO,,}"

log() { echo "[bootstrap] $*"; }

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
for tool in docker curl python3 openssl flock systemctl; do
    command -v "$tool" > /dev/null || { echo "missing dependency: $tool" >&2; exit 1; }
done
# The health checks of the deploy compose file use start_interval (Docker Engine 25 or newer).
docker_version=$(docker version --format '{{.Server.Version}}' 2> /dev/null || true)
[[ "${docker_version%%.*}" =~ ^[0-9]+$ && ${docker_version%%.*} -ge 25 ]] \
    || { echo "Docker Engine 25 or newer is needed (found: ${docker_version:-none})" >&2; exit 1; }

log "deploy user"
id deploy > /dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
usermod -aG docker deploy

log "directory layout in $AAP_ROOT"
install -d -o root -g root -m 755 "$AAP_ROOT" "$AAP_ROOT/bin" "$AAP_ROOT/edge"
install -d -o deploy -g deploy -m 750 "$AAP_ROOT/dev" "$AAP_ROOT/prod" "$AAP_ROOT/releases"
# Uploaded files of each environment (epic E11), bind-mounted into the backend. Only the backend's
# user may read them.
for env_name in dev prod; do
    install -d -o "$APP_UID" -g "$APP_UID" -m 700 "$AAP_ROOT/$env_name/files"
done

cat > "$AAP_ROOT/aap.conf" <<EOF
AAP_ROOT=$AAP_ROOT
REPO=$REPO
IMAGE=$IMAGE
DISK_BUDGET_GB=$DISK_BUDGET_GB
EOF
chmod 644 "$AAP_ROOT/aap.conf"

install -o root -g root -m 755 "$HERE/ssh-gate.sh" "$AAP_ROOT/bin/ssh-gate"

# Release directories placed before task 011 (2026-12) have no DEPLOY_FROM, and one of a pull
# request may hold the branch's own deploy/, which a rollback or a backup would run (ssh-gate.sh
# now gives a pull request the scripts of main). Only the live releases matter (deploy/releases.sh):
# any other one never runs again, ssh-gate.sh downloads it again before a deploy and the clean-up
# removes it. Of a live one, a commit of main keeps its own deploy/ and is marked; any other gets
# the deploy/ of this bootstrap's commit of main, as ssh-gate.sh does for a pull request.
#
# Nothing here removes a release, whatever GitHub answers: a wrong answer can at most give a
# release newer scripts of main. Before acting, the deploy state must be readable, and GitHub must
# place both --source-sha and prod's current commit on main (another repository, a wrong REPO,
# answers "not found" for every commit) and answer plainly about every live release; otherwise
# nothing changes.
# shellcheck source=deploy/releases.sh
source "$HERE/releases.sh"  # live_release
mark_stop() { echo "release marks: $*; nothing changed, run bootstrap.sh again" >&2; exit 1; }
github_status() {  # <api path> <answer file> -> prints the HTTP status, 000 when unreachable
    local code
    code=$(curl -sS --retry 3 --max-time 30 -o "$2" -w '%{http_code}' \
        -H "Accept: application/vnd.github+json" \
        "https://api.github.com/repos/$REPO/$1") || code=000
    printf '%s\n' "$code"
}
ask_on_main() {  # <sha> <answer file> -> prints True, False, or the reason it cannot tell
    local code
    code=$(github_status "compare/main...$1" "$2")
    case $code in
        200) python3 -c '
import json, sys
status = json.load(open(sys.argv[1])).get("status")
print({"identical": "True", "behind": "True", "ahead": "False", "diverged": "False"}.get(
    status, "an unknown compare status"))' "$2" 2> /dev/null || echo "an answer that is not JSON" ;;
        404 | 422) echo False ;;  # not a commit of this repository (any more)
        *) echo "HTTP $code" ;;
    esac
}
mark_releases() {
    local dir sha answer anchor verdict lock
    local -a unmarked=() anchors=()
    local -A on=()
    for dir in "$AAP_ROOT/releases"/*; do
        sha=${dir##*/}
        [[ "$sha" =~ ^[0-9a-f]{40}$ && -d "$dir" && ! -L "$dir" && ! -f "$dir/DEPLOY_FROM" ]] \
            || continue
        # A run stopped between the two renames below: the release gets its scripts back.
        if [[ ! -e "$dir/deploy" && -d "$dir/.deploy.old" && ! -L "$dir/.deploy.old" ]]; then
            mv -T "$dir/.deploy.old" "$dir/deploy"
        fi
        live_release "$sha" && unmarked+=("$sha")
    done
    [[ ${#unmarked[@]} -gt 0 ]] || return 0  # GitHub is asked only when there is work
    releases_state_ok || mark_stop "the current release of an environment cannot be read"
    # The anchors: this bootstrap's own commit and prod's current one must be on main of REPO.
    # Another repository (a wrong REPO) answers "not found", a rewritten main "diverged".
    [[ "$SOURCE_SHA" =~ ^[0-9a-f]{40}$ ]] \
        || mark_stop "pass --source-sha <the commit of main this deploy/ comes from>"
    anchors=("$SOURCE_SHA")
    anchor=$(head -n 1 "$AAP_ROOT/prod/current_sha" 2> /dev/null || true)
    [[ ! "$anchor" =~ ^[0-9a-f]{40}$ ]] || anchors+=("$anchor")
    answer=$(mktemp)
    for anchor in "${anchors[@]}"; do
        verdict=$(ask_on_main "$anchor" "$answer")
        if [[ "$verdict" != True ]]; then
            rm -f "$answer"
            mark_stop "GitHub does not place $anchor on main of $REPO ($verdict):" \
                "a wrong REPO or --source-sha, or a rewritten main"
        fi
    done
    for sha in "${unmarked[@]}"; do
        verdict=$(ask_on_main "$sha" "$answer")
        [[ "$verdict" == True || "$verdict" == False ]] \
            || { rm -f "$answer"; mark_stop "GitHub cannot say whether $sha is on main ($verdict)"; }
        on[$sha]=$verdict
    done
    rm -f "$answer"
    # Under the deploy lock, so no deploy places or starts a release meanwhile; each directory is
    # checked again right before it changes.
    lock="$AAP_ROOT/releases/.deploy.lock"
    [[ -e "$lock" ]] || install -o deploy -g deploy -m 644 /dev/null "$lock"
    exec 7>> "$lock"
    flock -x -w "${MARK_LOCK_WAIT:-900}" 7 \
        || mark_stop "a deploy holds the releases (waited ${MARK_LOCK_WAIT:-900} s)"
    for sha in "${unmarked[@]}"; do
        dir="$AAP_ROOT/releases/$sha"
        [[ -d "$dir" && ! -L "$dir" && ! -f "$dir/DEPLOY_FROM" ]] || continue
        case ${on[$sha]} in
            True) printf '%s\n' "$sha" > "$dir/DEPLOY_FROM" ;;
            False)
                log "release $sha is no commit of main: it gets deploy/ of $SOURCE_SHA"
                rm -rf -- "$dir/.deploy.new" "$dir/.deploy.old"
                cp -a "$HERE" "$dir/.deploy.new"
                chown -R deploy:deploy "$dir/.deploy.new"
                [[ ! -e "$dir/deploy" ]] || mv -T "$dir/deploy" "$dir/.deploy.old"
                mv -T "$dir/.deploy.new" "$dir/deploy"
                rm -rf -- "$dir/.deploy.old"  # the branch's own scripts
                printf '%s\n' "$SOURCE_SHA" > "$dir/DEPLOY_FROM"
                ;;
            *) mark_stop "no plain answer for $sha" ;;
        esac
        chown deploy:deploy "$dir/DEPLOY_FROM"
    done
    exec 7>&-
}
log "release directories placed before DEPLOY_FROM"
mark_releases

install -d -o root -g root -m 755 /home/deploy/.ssh
if [[ -n "${DEPLOY_PUBKEY_FILE:-}" ]]; then
    log "CI deploy key (forced command, no shell, no forwarding)"
    {
        printf 'restrict,command="%s/bin/ssh-gate" ' "$AAP_ROOT"
        cat "$DEPLOY_PUBKEY_FILE"
    } > /home/deploy/.ssh/authorized_keys
    chown root:root /home/deploy/.ssh/authorized_keys
    chmod 644 /home/deploy/.ssh/authorized_keys
elif [[ -s /home/deploy/.ssh/authorized_keys ]]; then
    log "CI deploy key: kept (pass DEPLOY_PUBKEY_FILE to replace it)"
else
    echo "DEPLOY_PUBKEY_FILE is required on the first run" >&2
    exit 1
fi

for env_name in dev prod; do
    env_file="$AAP_ROOT/$env_name/.env"
    if [[ ! -f "$env_file" ]]; then
        log "generating database secret for $env_name"
        printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > "$env_file"
    fi
    # Login secrets (epic E7) and the health key (E17 H4): added once, never rotated here
    # (rotating the login secrets signs everyone out).
    # A hand-edited file may lack its final newline; never glue a secret onto the last line.
    [[ -z "$(tail -c1 "$env_file")" ]] || echo >> "$env_file"
    for secret_name in JWT_SECRET_KEY AUTH_HASH_SECRET HEALTH_TOKEN; do
        if ! grep -q "^${secret_name}=" "$env_file"; then
            log "generating $secret_name for $env_name"
            printf '%s=%s\n' "$secret_name" "$(openssl rand -hex 32)" >> "$env_file"
        fi
    done
    chown deploy:deploy "$env_file"
    chmod 600 "$env_file"
done

# One edge network per environment (epic E17, H1), plus the shared network of older releases,
# kept while a rollback to one of them is possible (deploy/edge/networks.project.yml).
for network in aap-edge-prod aap-edge-dev aap-edge; do
    log "docker network $network"
    docker network inspect "$network" > /dev/null 2>&1 || docker network create "$network" > /dev/null
done

log "edge proxy: https://$PROD_HOST:$HTTPS_PORT (prod), https://$DEV_HOST:$HTTPS_PORT (dev)"
install -d -o root -g root -m 755 "$AAP_ROOT/edge/caddy"
# Validate the new Caddyfile before it replaces the running one: a broken edge would take down
# every environment. A change of the edge compose file recreates the container (a few seconds
# offline for dev and prod).
# The edge image comes from the edge compose file, its only pin (epic E17 H2).
caddy_image=$(sed -n 's/^ *image: *//p' "$HERE/edge/docker-compose.yml")
if ! validate_output=$(docker run --rm -v "$HERE/edge:/etc/caddy:ro" -e HTTPS_PORT="$HTTPS_PORT" \
    -e PROD_HOST="$PROD_HOST" -e DEV_HOST="$DEV_HOST" "$caddy_image" \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1); then
    echo "$validate_output" | tail -5 >&2
    echo "edge/Caddyfile does not validate; the running edge proxy was left as it is" >&2
    exit 1
fi
install -m 644 "$HERE/edge/docker-compose.yml" "$HERE/edge/networks.project.yml" "$AAP_ROOT/edge/"
install -m 644 "$HERE/edge/Caddyfile" "$HERE/edge/site.caddy" "$AAP_ROOT/edge/caddy/"
rm -f "$AAP_ROOT/edge/caddy/environment.caddy"  # the snippet before site.caddy
rm -f "$AAP_ROOT/edge/Caddyfile"  # pre-directory-mount layout
cat > "$AAP_ROOT/edge/.env" <<EOF
HTTPS_PORT=$HTTPS_PORT
PROD_HOST=$PROD_HOST
DEV_HOST=$DEV_HOST
EOF
edge_compose() {
    docker compose -p aap-edge -f "$AAP_ROOT/edge/docker-compose.yml" \
        -f "$AAP_ROOT/edge/networks.project.yml" --env-file "$AAP_ROOT/edge/.env" "$@"
}
edge_compose up -d --remove-orphans
# A Caddyfile change does not recreate the container, so reload explicitly (Caddy may still be
# starting, hence the retries; the last error is shown if every attempt fails).
reloaded=false
for _ in $(seq 1 15); do
    if reload_output=$(edge_compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile 2>&1); then
        reloaded=true
        break
    fi
    sleep 1
done
$reloaded || { echo "caddy reload failed: $reload_output" >&2; exit 1; }

log "disk check (hourly systemd timer; docs/BACKLOG.md B-11)"
install -o root -g root -m 755 "$HERE/host/aap-disk-check.sh" "$AAP_ROOT/bin/aap-disk-check"
install -o root -g root -m 644 "$HERE/host/aap-disk-check.service" "$HERE/host/aap-disk-check.timer" \
    /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now aap-disk-check.timer > /dev/null

# Backups (epic E13 R6, docs/DEPLOYMENT.md "Backups"): the script and the timers of every
# environment; a timer runs only where /opt/aap/<env>/backup.env exists.
log "backups (timers per environment, on where backup.env exists)"
install -o root -g root -m 755 "$HERE/host/aap-backup.sh" "$AAP_ROOT/bin/aap-backup"
for unit in aap-backup@.service aap-backup@.timer aap-backup-verify@.service \
    aap-backup-verify@.timer; do
    install -o root -g root -m 644 "$HERE/host/$unit" /etc/systemd/system/
done
systemctl daemon-reload
for env_name in dev prod; do
    if [[ -f "$AAP_ROOT/$env_name/backup.env" ]]; then
        chmod 600 "$AAP_ROOT/$env_name/backup.env"
        chown root:root "$AAP_ROOT/$env_name/backup.env"
        systemctl enable --now "aap-backup@$env_name.timer" "aap-backup-verify@$env_name.timer" \
            > /dev/null
    else
        systemctl disable --now "aap-backup@$env_name.timer" \
            "aap-backup-verify@$env_name.timer" > /dev/null 2>&1 || true
    fi
done

# Host-wide settings affect every service on the host, so they are applied only when the host
# file asks for them; an empty value leaves the host as it is.
journal_dropin=/etc/systemd/journald.conf.d/aap.conf
if [[ -n "$HOST_JOURNAL_MAX" ]]; then
    wanted=$(printf '[Journal]\nSystemMaxUse=%s' "$HOST_JOURNAL_MAX")
    if [[ "$(cat "$journal_dropin" 2> /dev/null)" != "$wanted" ]]; then
        log "host: system journal limited to $HOST_JOURNAL_MAX"
        install -d -m 755 /etc/systemd/journald.conf.d
        printf '%s\n' "$wanted" > "$journal_dropin"
        systemctl restart systemd-journald
    fi
elif [[ -f "$journal_dropin" ]]; then
    log "host: journal limit removed (HOST_JOURNAL_MAX is empty)"
    rm -f "$journal_dropin"
    systemctl restart systemd-journald
fi
if [[ -n "$HOST_SWAP_SIZE" ]]; then
    if swapon --show --noheadings | grep -q .; then
        log "host: swap already present, left as it is"
    else
        log "host: swap file /swapfile of $HOST_SWAP_SIZE"
        fallocate -l "$HOST_SWAP_SIZE" /swapfile
        chmod 600 /swapfile
        mkswap /swapfile > /dev/null
        swapon /swapfile
        grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
fi

# Images of an earlier repository name (the deploy clean-up only knows the current IMAGE).
# Opt-in, because a rollback to a commit before the rename needs them; images used by a container
# are never removed. Plain names only, no pattern or digest that `docker image ls` would widen,
# and never a tag of this host's own image, whose tags are the releases of dev and prod (each
# listed tag is checked, not only the name).
remove_old_images() {
    local old_image ref removed owner=${REPO%%/*}
    owner=${owner,,}  # only images of the project's own owner: never another service's
    for old_image in $REMOVE_IMAGES_OF; do
        if [[ ! "$old_image" =~ ^[a-z0-9]+([._/-][a-z0-9]+)*$ || "$old_image" == "$IMAGE" \
            || "$old_image" != "ghcr.io/$owner/"* ]]; then
            echo "REMOVE_IMAGES_OF: $old_image is no plain name of another image of" \
                "ghcr.io/$owner; nothing removed" >&2
            exit 1
        fi
        removed=0
        while IFS= read -r ref; do
            [[ "${ref%:*}" == "$old_image" && "${ref%:*}" != "$IMAGE" ]] || continue
            docker image rm "$ref" > /dev/null 2>&1 && removed=$((removed + 1))
        done < <(docker image ls "$old_image" --format '{{.Repository}}:{{.Tag}}' | grep -v ':<none>$' || true)
        log "host: removed $removed image(s) of $old_image"
    done
}
remove_old_images

printf '%s bootstrap source=%s host=%s https_port=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "${SOURCE_SHA:-unknown}" "$(basename "${HOST_FILE:-environment}")" "$HTTPS_PORT" \
    >> "$AAP_ROOT/host-history"
log "done"

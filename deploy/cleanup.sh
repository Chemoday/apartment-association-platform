#!/usr/bin/env bash
# Remove the project's images and release directories that no environment needs any more.
#
#   cleanup.sh
#
# Run by deploy.sh after a healthy deploy, as the "deploy" user. What is live is the one rule of
# releases.sh (the current and previous release of every environment, a release changed in the
# last two hours, the release a container runs from); it is asked right before each removal.
# Every image of the project is tagged with its commit, so `docker image prune` never removes one
# (docs/BACKLOG.md B-11). Images of other services on the host are never touched: only tags of
# $IMAGE are listed.
#
# A deploy of the other environment may be pulling or starting an image right now: every deploy
# (and ssh-gate.sh while it places a release) holds a shared lock on
# $AAP_ROOT/releases/.deploy.lock, and this script only works when it gets the exclusive lock at
# once; otherwise it skips and the next deploy cleans up. A rollback to a release from before
# task 011 (2026-12) runs that release's own scripts, which take no lock: the two-hour rule keeps
# what it uses.
set -euo pipefail

# shellcheck source=/dev/null
source "${AAP_CONF:-/opt/aap/aap.conf}"  # AAP_ROOT, IMAGE, ENVIRONMENTS (optional)

log() { echo "[cleanup $(date -u +%H:%M:%S)] $*"; }

RELEASES="$AAP_ROOT/releases"
exec 8> "$RELEASES/.deploy.lock"
if ! flock -x -n 8; then
    log "another deploy is running; skipped"
    exit 0
fi

# shellcheck source=deploy/releases.sh
source "$(dirname "${BASH_SOURCE[0]}")/releases.sh"  # live_release, releases_state_ok

if ! releases_state_ok; then
    log "the current release of an environment cannot be read; nothing removed"
    exit 0
fi
current=0
for env_name in $(release_environments); do
    [[ -s "$AAP_ROOT/$env_name/current_sha" ]] && current=$((current + 1))
done
if [[ $current -eq 0 ]]; then
    log "no environment has a current release; nothing removed"
    exit 0
fi

# Each removal asks live_release right before it, so a release placed meanwhile stays.
removed=0
while IFS= read -r tag; do
    [[ "$tag" =~ ^[0-9a-f]{40}$ ]] || continue  # never touch other tags (main, latest, <none>)
    live_release "$tag" && continue
    if docker image rm "$IMAGE:$tag" > /dev/null 2>&1; then
        removed=$((removed + 1))
    else
        log "could not remove image $IMAGE:$tag (still in use?)"
    fi
done < <(docker image ls "$IMAGE" --format '{{.Tag}}')

dirs=0
for dir in "$RELEASES"/*; do
    sha=${dir##*/}
    # A real directory named by a full commit; never a link (rm would empty its target).
    [[ "$sha" =~ ^[0-9a-f]{40}$ && -d "$dir" && ! -L "$dir" ]] || continue
    live_release "$sha" && continue
    rm -rf -- "$dir"
    dirs=$((dirs + 1))
done
# A release that a stopped ssh-gate.sh or install.sh left only aside goes back first; then the
# downloads they never finished, and old directories they replaced, are removed. By ctime: a
# rename keeps a directory's old mtime, and a release just moved aside is not old.
for aside in "$RELEASES"/.replaced.*; do
    sha=${aside#"$RELEASES/.replaced."}
    sha=${sha%%.*}
    [[ "$sha" =~ ^[0-9a-f]{40}$ && -d "$aside" && ! -L "$aside" && ! -e "$RELEASES/$sha" ]] \
        || continue
    log "putting back the release $sha a stopped run left aside"
    mv -T "$aside" "$RELEASES/$sha"
done
find "$RELEASES" -maxdepth 1 \( -name '.incoming.*' -o -name '.replaced.*' \) -cmin +60 \
    -exec rm -rf -- {} + 2> /dev/null || true

log "removed $removed image(s) and $dirs release director(ies)"

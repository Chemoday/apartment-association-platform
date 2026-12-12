#!/usr/bin/env bash
# SSH forced command for the CI deploy key (installed by bootstrap.sh as /opt/aap/bin/ssh-gate).
#
# The key cannot open a shell; it can only run:
#   deploy <dev|prod> <40-char commit sha> <image digest sha256:...>
#   status
# For "deploy", an optional GHCR token is read from the first line of stdin.
#
# Whatever runs on the host comes from main: a commit of main brings its own deploy/; the head of
# an open pull request (dev only) brings only its image, and runs with deploy/ of the newest commit
# of main, so a branch can never change what the host executes (docs/DEPLOYMENT.md "Pipeline").
set -euo pipefail

# shellcheck source=/dev/null
source "${AAP_CONF:-/opt/aap/aap.conf}"  # AAP_ROOT, REPO, IMAGE

# The last digest of a commit in a history ("<time> <sha> <digest>"); the same program in
# deploy.sh, ssh-gate.sh and aap-backup.sh (tests/ops/test_ssh_gate.py checks it).
LAST_DIGEST_AWK='$2 == sha && $3 ~ /^sha256:[0-9a-f]+$/ && length($3) == 71 {d = $3} END {if (d) print d}'

fail() { echo "ssh-gate: $*" >&2; exit 2; }

read -r -a args <<< "${SSH_ORIGINAL_COMMAND:-}"

github_api() {
    curl -fsSL --retry 3 -H "Accept: application/vnd.github+json" "https://api.github.com/repos/${REPO}/$1"
}

# Forks share the object store with the parent repo, so "the SHA exists" is not enough: a commit
# must be on main (dev, prod) or be the head of an open same-repo pull request (dev only).
on_main() {
    github_api "compare/main...$1" \
        | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["status"] not in ("identical", "behind"))'
}

open_pr_head() {
    local sha=$1
    github_api "commits/${sha}/pulls" | python3 -c '
import json, sys
sha, repo = sys.argv[1], sys.argv[2]
ok = any(
    pr["state"] == "open" and pr["head"]["sha"] == sha and pr["head"]["repo"]["full_name"] == repo
    for pr in json.load(sys.stdin)
)
sys.exit(not ok)' "$sha" "$REPO"
}

main_head() {
    github_api "commits/main" | python3 -c 'import json, sys; print(json.load(sys.stdin)["sha"])'
}

# The release directory of <sha> holds deploy/ of <scripts_from> (the commit itself, or main's
# head for a pull request) and records it in DEPLOY_FROM; deploy.sh runs from there, and so does a
# later rollback to <sha>. A directory without DEPLOY_FROM (placed before task 011, 2026-12) may
# hold a pull request's own scripts: it is downloaded again.
place_release() {
    local sha=$1 scripts_from=$2 release_dir="$AAP_ROOT/releases/$1" lone
    # A gate stopped between the two renames below left the release only aside: it goes back.
    if [[ ! -e "$release_dir" ]]; then
        for lone in "$AAP_ROOT/releases/.replaced.$sha".*; do
            if [[ -d "$lone" && ! -L "$lone" ]]; then mv -T "$lone" "$release_dir"; break; fi
        done
    fi
    if [[ -f "$release_dir/deploy/deploy.sh" \
        && "$(cat "$release_dir/DEPLOY_FROM" 2> /dev/null)" == "$scripts_from" ]]; then
        # A fresh mtime keeps the release from deploy/cleanup.sh while this deploy starts.
        touch "$release_dir"
        return 0
    fi
    local tmp
    tmp=$(mktemp -d "$AAP_ROOT/releases/.incoming.XXXXXX")
    if ! curl -fsSL --retry 3 "https://codeload.github.com/${REPO}/tar.gz/${scripts_from}" \
        | tar -xz -C "$tmp" --strip-components=1 --wildcards '*/deploy/*'; then
        rm -rf "$tmp"
        fail "cannot download deploy/ of commit $scripts_from"
    fi
    # Only the top-level deploy/ (the pattern also matches a deploy/ deeper in the tree).
    find "$tmp" -mindepth 1 -maxdepth 1 ! -name deploy -exec rm -rf -- {} +
    printf '%s\n' "$scripts_from" > "$tmp/DEPLOY_FROM"
    chmod 755 "$tmp"
    # Moved aside first and removed only once the new one is in place: nothing is lost when the
    # gate stops halfway (the next run puts an aside release back, above).
    local aside=""
    if [[ -e "$release_dir" ]]; then
        aside="$AAP_ROOT/releases/.replaced.$sha.$$"
        mv -T "$release_dir" "$aside"
    fi
    mv -T "$tmp" "$release_dir"
    [[ -z "$aside" ]] || rm -rf -- "$aside"
}

# The image a deploy runs, by digest; prod runs the bytes dev ran.
dev_digest() {  # <sha> -> the digest of its last healthy deploy to dev, if dev recorded one
    awk -v sha="$1" "$LAST_DIGEST_AWK" \
        "$AAP_ROOT/dev/history" 2> /dev/null
}

case "${args[0]:-}" in
    deploy)
        [[ ${#args[@]} -eq 4 ]] || fail "usage: deploy <dev|prod> <sha> <image digest>"
        env=${args[1]} sha=${args[2]} digest=${args[3]}
        [[ "$env" =~ ^(dev|prod)$ ]] || fail "unknown environment: $env"
        [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || fail "sha must be a full 40-char commit hash"
        [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "the image digest must look like sha256:<64 hex>"
        if [[ "$env" == prod ]]; then
            on_main "$sha" || fail "prod only runs commits on main; $sha is not on main"
            awk -v sha="$sha" '$2 == sha {found = 1} END {exit !found}' "$AAP_ROOT/dev/history" 2> /dev/null \
                || fail "commit $sha was never deployed to dev; promote only what dev has run"
            ran=$(dev_digest "$sha")
            [[ -z "$ran" || "$ran" == "$digest" ]] \
                || fail "dev ran $sha as $ran, not $digest; promote only the image dev has run"
            scripts_from=$sha
        elif on_main "$sha"; then
            scripts_from=$sha
        elif open_pr_head "$sha"; then
            scripts_from=$(main_head) && [[ "$scripts_from" =~ ^[0-9a-f]{40}$ ]] \
                || fail "cannot find the newest commit of main"
        else
            fail "commit $sha is neither on main nor an open PR head of $REPO"
        fi
        GHCR_TOKEN=""
        if [[ ! -t 0 ]]; then
            IFS= read -r -t 5 GHCR_TOKEN || true
        fi
        export GHCR_TOKEN
        unset AAP_IMAGE_DIGEST  # deploy.sh runs the digest checked here, never one from outside
        # The clean-up removes nothing while a deploy holds this lock (deploy.sh takes it again).
        exec 9> "$AAP_ROOT/releases/.deploy.lock"
        flock -s 9
        place_release "$sha" "$scripts_from"
        printf '%s\n' "$digest" > "$AAP_ROOT/releases/$sha/IMAGE_DIGEST"
        exec bash "$AAP_ROOT/releases/$sha/deploy/deploy.sh" "$env" "$sha"
        ;;
    status)
        for env in dev prod; do
            printf '%s current=%s previous=%s\n' "$env" \
                "$(cat "$AAP_ROOT/$env/current_sha" 2>/dev/null || echo none)" \
                "$(cat "$AAP_ROOT/$env/previous_sha" 2>/dev/null || echo none)"
        done
        ;;
    *)
        fail "command not allowed: ${SSH_ORIGINAL_COMMAND:-<empty>}"
        ;;
esac

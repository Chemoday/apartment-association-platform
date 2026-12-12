# shellcheck shell=bash
# Which releases a host needs now: sourced by every script that removes release directories or
# images (cleanup.sh, bootstrap.sh). Nothing a live release needs is ever removed, whatever an
# outside answer says (docs/DEPLOYMENT.md "Server layout").
#
# Needs AAP_ROOT; ENVIRONMENTS lists the environments of the host (default "dev prod").

# Whether every environment's state can be read: an environment that was deployed has a full
# commit in current_sha. An empty or broken one (a full disk while it was written) means the live
# set is not known, and nothing may be removed.
releases_state_ok() {
    local env_name sha
    for env_name in ${ENVIRONMENTS:-dev prod}; do
        [[ -e "$AAP_ROOT/$env_name/current_sha" ]] || continue
        sha=$(head -n 1 "$AAP_ROOT/$env_name/current_sha" 2> /dev/null || true)
        [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || return 1
    done
}

# live_release <sha>: the current or previous release of an environment, or a release whose
# directory changed in the last two hours (ssh-gate.sh or install.sh placed or touched it, and
# its deploy may not hold the deploy lock yet). Asked right before each removal, never once ahead.
live_release() {
    local sha=$1 env_name state
    for env_name in ${ENVIRONMENTS:-dev prod}; do
        for state in current_sha previous_sha; do
            [[ "$(head -n 1 "$AAP_ROOT/$env_name/$state" 2> /dev/null || true)" == "$sha" ]] \
                && return 0
        done
    done
    [[ -n "$(find "$AAP_ROOT/releases/$sha" -maxdepth 0 -mmin -120 2> /dev/null)" ]]
}

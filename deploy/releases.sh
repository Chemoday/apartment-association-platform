# shellcheck shell=bash
# Which releases a host needs now: sourced by every script that removes release directories or
# images (cleanup.sh, bootstrap.sh). Nothing a live release needs is ever removed, whatever an
# outside answer or a setting says (docs/DEPLOYMENT.md "Server layout").
#
# Needs AAP_ROOT. The environments are those ENVIRONMENTS names (default "dev prod") and every
# other directory of AAP_ROOT that holds deploy state: a wrong list never hides a live release.

release_environments() {
    local names=" ${ENVIRONMENTS:-dev prod} " file name
    for file in "$AAP_ROOT"/*/current_sha "$AAP_ROOT"/*/previous_sha "$AAP_ROOT"/*/history; do
        [[ -e "$file" ]] || continue
        name=${file%/*}
        name=${name##*/}
        [[ "$name" == releases || "$names" == *" $name "* ]] || names+="$name "
    done
    printf '%s\n' "$names"
}

# Whether the state of every environment can be read: one that was ever deployed (it has a
# history) has a full commit in current_sha, and a previous_sha that exists holds one too. A
# missing or broken file (deleted by hand, or emptied by a full disk) means the live set is not
# known, and nothing may be removed.
releases_state_ok() {
    local env_name state sha
    for env_name in $(release_environments); do
        if [[ ! -e "$AAP_ROOT/$env_name/current_sha" ]]; then
            [[ ! -s "$AAP_ROOT/$env_name/history" ]] || return 1
        fi
        for state in current_sha previous_sha; do
            [[ -e "$AAP_ROOT/$env_name/$state" ]] || continue
            sha=$(head -n 1 "$AAP_ROOT/$env_name/$state" 2> /dev/null || true)
            [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || return 1
        done
    done
}

# live_release <sha>: the current or previous release of an environment; a release whose
# directory changed in the last two hours (ssh-gate.sh or install.sh placed or touched it, and its
# deploy may not hold the deploy lock yet); or the release a backend container of the host was
# started from (Compose records the path of its file), whatever the state files say. When Docker
# cannot answer, every release is live. Asked right before each removal, never once ahead.
live_release() {
    local sha=$1 env_name state started
    for env_name in $(release_environments); do
        for state in current_sha previous_sha; do
            [[ "$(head -n 1 "$AAP_ROOT/$env_name/$state" 2> /dev/null || true)" == "$sha" ]] \
                && return 0
        done
    done
    [[ -z "$(find "$AAP_ROOT/releases/$sha" -maxdepth 0 -mmin -120 2> /dev/null)" ]] || return 0
    # The backend only: the database container is rarely recreated, and its label would keep an
    # old release live for good.
    started=$(docker ps -a --filter label=com.docker.compose.service=backend \
        --format '{{.Label "com.docker.compose.project.config_files"}}' 2> /dev/null) || return 0
    [[ "$started" == *"/releases/$sha/"* ]]
}

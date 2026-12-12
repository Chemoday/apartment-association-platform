# ruff: noqa: E501  (the table quotes the scripts' lines as they are)
"""Every deletion the host scripts can make, reviewed (task 011, CTO reviews D1-D12 and N1-N11).

A script that removes a directory, a file, a container, an image, a volume or backup snapshots on
a host, or that overwrites the deploy state, can lose what an environment needs right now. Each
such line of deploy/ and install/ is listed here with the reason it is safe; a new or changed one
fails this test until it is reviewed and listed. The rule for release directories and images is
deploy/releases.sh: nothing a live release needs is removed, whatever an outside answer says.
"""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DELETION = re.compile(
    r"(?<![-\w])rm\b"  # rm in any form (rm -f, rm -rf, rm -Rf, rm --recursive, docker rm)
    r"|\s-delete(\s|$)"  # find -delete
    r"|\b(rmi|truncate|rmdir|unlink|shred)\b"
    r"|\b(docker|restic)\b.*\bprune\b"
    r"|\bdocker\b.*\bremove\b"
    r"|\bdown\b.*(\s-v\b|--volumes)"
    r"|\brestic\s+forget\b"
    r"|--delete(\s|$)"  # rsync --delete
    r"|\bdown\b"  # docker compose down, with or without volumes
    # the deploy state, written, copied, linked or moved onto, also through write_state
    r"|(>|\bmv\b[^#]*)\s*\S*(current_sha|previous_sha|/history|IMAGE_DIGEST|DEPLOY_FROM)"
    r"|\b(cp|tee|install|ln)\b.*(current_sha|previous_sha|/history|IMAGE_DIGEST|DEPLOY_FROM)"
    r"|\bwrite_state\b|>\||\bsed\s+-i\b"
    # a release moved out of the way (the first half of a removal) or onto
    r"|\bmv\b.*(release_dir|aside|\.replaced|\.deploy\.old|\.deploy\.new|/releases/)"
)
TEMPORARY = "its own temporary file or directory"
UNINSTALL = "uninstall --delete-data: asked for, confirmed, on an installation's own server"

# (file, the line without its indentation): (how many times, why it is safe)
REVIEWED: dict[tuple[str, str], tuple[int, str]] = {
    # bootstrap.sh
    ("deploy/bootstrap.sh", 'rm -f "$answer"'): (2, TEMPORARY),
    ("deploy/bootstrap.sh",
     '|| { rm -f "$answer"; mark_stop "GitHub cannot say whether $sha is on main ($verdict)"; }'): (
        1, TEMPORARY),
    ("deploy/bootstrap.sh", "True) printf '%s\\n' \"$sha\" > \"$dir/DEPLOY_FROM\" ;;"): (
        1, "marks a live release of main: adds a file, removes nothing"),
    ("deploy/bootstrap.sh", 'rm -rf -- "$dir/.deploy.new" "$dir/.deploy.old"'): (
        1, "leftovers of a stopped run; .deploy.old is put back first when deploy/ is missing"),
    ("deploy/bootstrap.sh", "rm -rf -- \"$dir/.deploy.old\"  # the branch's own scripts"): (
        1, "a branch's own scripts, once main's are in place"),
    ("deploy/bootstrap.sh", "printf '%s\\n' \"$SOURCE_SHA\" > \"$dir/DEPLOY_FROM\""): (
        1, "records main's scripts in a live release: adds a file"),
    ("deploy/bootstrap.sh",
     'rm -f "$AAP_ROOT/edge/caddy/environment.caddy"  # the snippet before site.caddy'): (
        1, "an edge file this bootstrap replaced"),
    ("deploy/bootstrap.sh", 'rm -f "$AAP_ROOT/edge/Caddyfile"  # pre-directory-mount layout'): (
        1, "an edge file this bootstrap replaced"),
    ("deploy/bootstrap.sh", 'rm -f "$journal_dropin"'): (
        1, "its own journald setting, when the host file drops it"),
    ("deploy/bootstrap.sh", 'docker image rm "$ref" > /dev/null 2>&1 && removed=$((removed + 1))'): (
        1, "REMOVE_IMAGES_OF: a plain other name, each tag checked not to be the host's own"),
    ("deploy/bootstrap.sh", 'mv -T "$dir/.deploy.old" "$dir/deploy"'): (
        1, "puts a live release's scripts back after a stopped run"),
    ("deploy/bootstrap.sh", '[[ ! -e "$dir/deploy" ]] || mv -T "$dir/deploy" "$dir/.deploy.old"'): (
        1, "aside, put back by the next run when the swap stops halfway"),
    ("deploy/bootstrap.sh", 'mv -T "$dir/.deploy.new" "$dir/deploy"'): (
        1, "main's scripts into a live release, onto a path just moved aside"),
    # cleanup.sh
    ("deploy/cleanup.sh", 'mv -T "$aside" "$RELEASES/$sha"'): (
        1, "puts back a release a stopped run left aside, onto a missing path"),
    ("deploy/cleanup.sh", 'if docker image rm "$IMAGE:$tag" > /dev/null 2>&1; then'): (
        1, "only after live_release says no, right before (checked below)"),
    ("deploy/cleanup.sh", 'rm -rf -- "$dir"'): (
        1, "a real directory only after live_release says no, right before (checked below)"),
    ("deploy/cleanup.sh", "-exec rm -rf -- {} + 2> /dev/null || true"): (
        1, ".incoming.* and .replaced.* an hour after they were made or moved (ctime)"),
    # deploy.sh
    ("deploy/deploy.sh", 'rm -rf "$docker_config"'): (1, TEMPORARY),
    ("deploy/deploy.sh", "write_state() {  # <file> <commit>"): (
        1, "the state is written beside and renamed; a failure stops loudly"),
    ("deploy/deploy.sh", 'write_state "$ENV_DIR/previous_sha" "$previous"'): (
        1, "after a healthy start: the release that ran before"),
    ("deploy/deploy.sh", 'write_state "$ENV_DIR/current_sha" "$SHA"'): (
        1, "after a healthy start: the release that runs now"),
    ("deploy/deploy.sh", 'rm -f "$directory/$name.new"  # left read-only by an interrupted deploy'): (
        1, TEMPORARY),
    ("deploy/deploy.sh", 'docker rm -f "$MIGRATION_CONTAINER" > /dev/null 2>&1 || true'): (
        2, "its own one-off migration container"),
    ("deploy/deploy.sh",
     'echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $SHA $DIGEST" >> "$ENV_DIR/history"'): (
        1, "appends to the history, never truncates it"),
    # host/aap-backup.sh
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$RESTIC_CACHE'\")"): (
        1, "a temporary cache before the environment exists"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -f '$target.part'\")"): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh",
     "find \"$directory\" -name 'db-*.dump' -mtime +\"$LOCAL_DUMP_DAYS\" -delete"): (
        1, "local dumps past their days"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"docker rm -f '$scratch-db' > /dev/null 2>&1\" \\"): (
        1, "its own scratch database of a verify"),
    ("deploy/host/aap-backup.sh", "\"docker network rm '$scratch' > /dev/null 2>&1\")"): (
        1, "its own scratch network of a verify"),
    ("deploy/host/aap-backup.sh",
     'docker rm -f "$scratch-db" > /dev/null 2>&1 || true  # left by an interrupted run'): (
        1, "its own scratch database of a verify"),
    ("deploy/host/aap-backup.sh", 'docker network rm "$scratch" > /dev/null 2>&1 || true'): (
        1, "its own scratch network of a verify"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$listing'\")"): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh",
     'find "$ENV_DIR/files/blobs" -mindepth 1 -delete 2> /dev/null || true'): (
        1, "restore: only into an empty target or with --replace-data, after a safety snapshot"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$scratch'\")"): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh", '[[ -z "$EXPORT_SCRATCH" ]] || rm -rf "$EXPORT_SCRATCH"'): (
        1, TEMPORARY),
    ("deploy/host/aap-backup.sh", '[[ "$EXPORT_MADE_PASSWORD" != true ]] || rm -f "$EXPORT_PASSWORD"'): (
        1, "a failed export's own new password file"),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_TARGET"'): (
        1, "a failed export's own new repository"),
    ("deploy/host/aap-backup.sh", 'find "$EXPORT_TARGET" -mindepth 1 -delete'): (
        1, "a failed export's own new repository, in a folder that was empty before"),
    ("deploy/host/aap-backup.sh",
     '[[ -z "$EXPORT_MADE_PARENT" ]] || rmdir "$EXPORT_MADE_PARENT" 2> /dev/null || true'): (
        1, "the empty folder a failed export made"),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/config"'): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/clean"'): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/files"'): (1, TEMPORARY),
    ("deploy/host/aap-backup.sh",
     'restic forget $forget > /dev/null || fail "the runs could not be forgotten"'): (
        1, "explicit snapshot ids of whole runs the retention keeps no longer"),
    ("deploy/host/aap-backup.sh", "restic prune"): (1, "only data no snapshot refers to"),
    ("deploy/host/aap-backup.sh",
     'sed -i "s/^INSTANCE_ID=.*/INSTANCE_ID=$instance_id/" "$ENV_DIR/settings.env"'): (
        1, "restore: the installation id of the backup, a checked value, into the settings"),
    # ssh-gate.sh
    ("deploy/ssh-gate.sh", 'rm -rf "$tmp"'): (1, "its own failed download"),
    ("deploy/ssh-gate.sh",
     'find "$tmp" -mindepth 1 -maxdepth 1 ! -name deploy -exec rm -rf -- {} +'): (
        1, "the parts of its own download that are no deploy/"),
    ("deploy/ssh-gate.sh", "printf '%s\\n' \"$scripts_from\" > \"$tmp/DEPLOY_FROM\""): (
        1, "into its own download"),
    ("deploy/ssh-gate.sh", '[[ -z "$aside" ]] || rm -rf -- "$aside"'): (
        1, "the replaced release, once the new one is in place"),
    ("deploy/ssh-gate.sh",
     'if [[ -d "$lone" && ! -L "$lone" ]]; then mv -T "$lone" "$release_dir"; break; fi'): (
        1, "puts back a release a stopped gate left aside, onto a missing path"),
    ("deploy/ssh-gate.sh", 'mv -T "$release_dir" "$aside"'): (
        1, "aside under the deploy lock; put back by the next run or the clean-up if it stops"),
    ("deploy/ssh-gate.sh", 'mv -T "$tmp" "$release_dir"'): (
        1, "its own checked download, onto a path just moved aside"),
    ("deploy/ssh-gate.sh", "printf '%s\\n' \"$digest\" > \"$AAP_ROOT/releases/$sha/IMAGE_DIGEST\""): (
        1, "the digest of the deploy it starts; a rollback reads the environment's history"),
    # install.sh
    ("install/install.sh", 'rm -rf "$tmp"'): (9, "its own failed or unneeded download"),
    ("install/install.sh", 'rm -f "$tmp/.archive.tar.gz"'): (1, "its own download, once unpacked"),
    ("install/install.sh", 'rm -rf "$tmp/.download"'): (1, "its own download, once unpacked"),
    ("install/install.sh", "printf '%s\\n' \"$digest\" > \"$tmp/IMAGE_DIGEST\""): (
        1, "into its own download"),
    ("install/install.sh", '! -name release.json ! -name IMAGE_DIGEST -exec rm -rf -- {} +'): (
        1, "the parts of its own download that are no release"),
    ("install/install.sh", '[[ -z "$aside" ]] || rm -rf -- "$aside"'): (
        1, "the replaced release, once the new one is in place"),
    ("install/install.sh",
     'if [[ -d "$lone" && ! -L "$lone" ]]; then mv -T "$lone" "$AAP_ROOT/releases/$REF"; return 0; fi'): (
        1, "puts back a release a stopped run left aside, onto a missing path"),
    ("install/install.sh", 'mv -T "$release_dir" "$aside"'): (
        1, "aside; put back by the next run or the clean-up if it stops"),
    ("install/install.sh", 'mv -T "$1" "$release_dir"'): (
        1, "its own checked download, onto a path just moved aside"),
    ("install/install.sh", "printf '%s\\n' \"$digest\" > \"$AAP_ROOT/releases/$REF/IMAGE_DIGEST\""): (
        1, "a commit's first pull, written once when the release has no digest"),
    ("install/install.sh", "rm -f /swapfile"): (1, "its own swap file that could not be set up"),
    ("install/install.sh", 'rm -rf "$staged"'): (2, TEMPORARY),
    ("install/install.sh",
     'rm -f "$AAP_ROOT/edge/caddy/environment.caddy"  # the snippet of releases before site.caddy'): (
        1, "an edge file this installer replaced"),
    ("install/install.sh", 'rm -f "$file.new"'): (1, TEMPORARY),
    ("install/install.sh", 'rm -f "$file.err"'): (1, TEMPORARY),
    ("install/install.sh", "trap 'rm -rf \"$WORK_DIR\"' EXIT"): (1, TEMPORARY),
    # uninstall.sh
    ("install/uninstall.sh", '[[ ${#ids[@]} -eq 0 ]] || docker rm -f "${ids[@]}" > /dev/null'): (
        1, UNINSTALL),
    ("install/uninstall.sh", '[[ ${#ids[@]} -eq 0 ]] || docker volume rm "${ids[@]}" > /dev/null'): (
        1, UNINSTALL),
    ("install/uninstall.sh", '[[ ${#ids[@]} -eq 0 ]] || docker network rm "${ids[@]}" > /dev/null'): (
        1, UNINSTALL),
    ("install/uninstall.sh", "docker network rm aap-edge-site aap-edge > /dev/null 2>&1 || true"): (
        1, UNINSTALL),
    ("install/uninstall.sh",
     '[[ ${#ids[@]} -eq 0 ]] || docker image rm -f "${ids[@]}" > /dev/null 2>&1 || true'): (
        1, UNINSTALL),
    ("install/uninstall.sh",
     "rm -f /etc/systemd/system/aap-disk-check.service /etc/systemd/system/aap-disk-check.timer \\"): (
        1, UNINSTALL),
    ("install/uninstall.sh", 'rm -rf -- "$AAP_ROOT"'): (1, UNINSTALL),
}  # fmt: skip


def _scripts() -> list[Path]:
    return sorted([*(ROOT / "deploy").rglob("*.sh"), *(ROOT / "install").rglob("*.sh")])


def test_every_deletion_of_the_host_scripts_is_reviewed() -> None:
    found: Counter[tuple[str, str]] = Counter()
    for path in _scripts():
        for line in path.read_text().splitlines():
            text = line.strip()
            if not text.startswith("#") and DELETION.search(text):
                found[(str(path.relative_to(ROOT)), text)] += 1
    reviewed = Counter({key: count for key, (count, _) in REVIEWED.items()})
    new = found - reviewed
    gone = reviewed - found
    assert not new, f"review these deletions, then list them with a reason: {sorted(new)}"
    assert not gone, f"listed deletions no longer in the scripts: {sorted(gone)}"


def test_the_pattern_catches_every_form_of_a_deletion() -> None:
    for line in (
        'rm -Rf "$x"', 'rm --recursive "$x"', 'rm -fr "$x"', 'rm "$x"', 'find "$x" -delete',
        'find "$x" -exec rm {} +', "docker rm -v x", "docker rmi x", "docker image remove x",
        "docker system prune -af", "docker image prune", "docker compose down -v",
        "docker compose down --volumes", "restic forget --prune x", "restic prune", "truncate -s0 x",
        "rmdir x", "unlink x", 'echo x > "$ENV_DIR/current_sha"', 'mv "$x" "$ENV_DIR/previous_sha"',
        ': > "$ENV_DIR/history"', 'printf x > "$d/IMAGE_DIGEST"', 'echo x > "$d/DEPLOY_FROM"',
        'write_state "$f" x', 'cp x "$ENV_DIR/current_sha"', 'echo x | tee "$d/previous_sha"',
        'install -m 644 x "$d/IMAGE_DIGEST"', 'ln -sf x "$d/current_sha"', "echo x >| f",
        "sed -i s/a/b/ f", 'mv -T "$release_dir" "$aside"', 'mv "$x" "$AAP_ROOT/releases/$sha"',
        "docker compose down", "rsync -a --delete x y",
    ):  # fmt: skip
        assert DELETION.search(line), line
    for line in ("docker run --rm x", "usage: backup | prune", "case $COMMAND in prune) ;;"):
        assert not DELETION.search(line), line


def test_cleanup_asks_the_live_rule_right_before_each_removal() -> None:
    """The reason given above for cleanup.sh holds: each removal is guarded where it happens."""
    lines = (ROOT / "deploy" / "cleanup.sh").read_text().splitlines()
    for removal in ('docker image rm "$IMAGE:$tag"', 'rm -rf -- "$dir"'):
        at = next(i for i, line in enumerate(lines) if removal in line)
        assert any("live_release" in line and "continue" in line for line in lines[at - 3 : at]), (
            removal
        )

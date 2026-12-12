"""Every deletion the host scripts can make, reviewed (review of task 011, D1-D12).

A script that removes a directory, an image, a volume or backup snapshots on a host can lose
what an environment needs right now. Each such line of deploy/ and install/ is listed here with
the reason it is safe; a new one, or a changed one, fails this test until it is reviewed and
listed. The rule for release directories and images is deploy/releases.sh: nothing a live
release needs is removed, whatever an outside answer says.
"""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DELETION = re.compile(r"rm\s+-\w*r\w*|\s-delete(\s|$)|docker (image|volume) rm|restic forget")

# (file, the line without its indentation): (how many times, why it is safe)
REVIEWED = {
    ("deploy/bootstrap.sh", 'rm -rf -- "$dir/.deploy.new" "$dir/.deploy.old"'): (
        1,
        "leftovers of an interrupted mark_releases inside a live release, never the release",
    ),
    ("deploy/bootstrap.sh", 'rm -rf -- "$dir/.deploy.old"  # the branch\'s own scripts'): (
        1,
        "a branch's own scripts, after main's are in place",
    ),
    (
        "deploy/bootstrap.sh",
        'docker image rm "$ref" > /dev/null 2>&1 && removed=$((removed + 1))',
    ): (1, "REMOVE_IMAGES_OF only, which may never name this host's own image"),
    ("deploy/cleanup.sh", 'if docker image rm "$IMAGE:$tag" > /dev/null 2>&1; then'): (
        1,
        "only after live_release says no, asked right before",
    ),
    ("deploy/cleanup.sh", 'rm -rf -- "$dir"'): (
        1,
        "a real directory (no link) only after live_release says no, asked right before",
    ),
    ("deploy/cleanup.sh", "-exec rm -rf -- {} + 2> /dev/null || true"): (
        1,
        ".incoming.* and .replaced.* older than an hour",
    ),
    ("deploy/deploy.sh", 'rm -rf "$docker_config"'): (1, "its own temporary docker config"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$RESTIC_CACHE'\")"): (
        1,
        "a temporary cache before the environment exists",
    ),
    (
        "deploy/host/aap-backup.sh",
        'find "$directory" -name \'db-*.dump\' -mtime +"$LOCAL_DUMP_DAYS" -delete',
    ): (1, "local dumps past their days"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$listing'\")"): (1, "its own temporary"),
    (
        "deploy/host/aap-backup.sh",
        'find "$ENV_DIR/files/blobs" -mindepth 1 -delete 2> /dev/null || true',
    ): (1, "restore: only with --replace-data or an empty target, after a safety snapshot"),
    ("deploy/host/aap-backup.sh", "CLEANUPS+=(\"rm -rf '$scratch'\")"): (1, "its own temporary"),
    ("deploy/host/aap-backup.sh", '[[ -z "$EXPORT_SCRATCH" ]] || rm -rf "$EXPORT_SCRATCH"'): (
        1,
        "its own temporary",
    ),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_TARGET"'): (
        1,
        "a failed export's own new repository",
    ),
    ("deploy/host/aap-backup.sh", 'find "$EXPORT_TARGET" -mindepth 1 -delete'): (
        1,
        "a failed export's own new repository, when the folder existed before",
    ),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/config"'): (1, "its own temporary"),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/clean"'): (1, "its own temporary"),
    ("deploy/host/aap-backup.sh", 'rm -rf "$EXPORT_SCRATCH/files"'): (1, "its own temporary"),
    (
        "deploy/host/aap-backup.sh",
        'restic forget $forget > /dev/null || fail "the runs could not be forgotten"',
    ): (1, "explicit snapshot ids of whole runs the retention keeps no longer"),
    ("deploy/ssh-gate.sh", 'rm -rf "$tmp"'): (1, "its own failed download"),
    (
        "deploy/ssh-gate.sh",
        'find "$tmp" -mindepth 1 -maxdepth 1 ! -name deploy -exec rm -rf -- {} +',
    ): (1, "the parts of its own download that are no deploy/"),
    ("deploy/ssh-gate.sh", '[[ -z "$aside" ]] || rm -rf -- "$aside"'): (
        1,
        "the replaced release, once the new one is in place",
    ),
    ("install/install.sh", 'rm -rf "$tmp"'): (9, "its own failed or unneeded download"),
    ("install/install.sh", 'rm -rf "$tmp/.download"'): (1, "its own download, once unpacked"),
    ("install/install.sh", "! -name release.json ! -name IMAGE_DIGEST -exec rm -rf -- {} +"): (
        1,
        "the parts of its own download that are no release",
    ),
    ("install/install.sh", '[[ -z "$aside" ]] || rm -rf -- "$aside"'): (
        1,
        "the replaced release, once the new one is in place",
    ),
    ("install/install.sh", 'rm -rf "$staged"'): (2, "its own staged edge files"),
    ("install/install.sh", "trap 'rm -rf \"$WORK_DIR\"' EXIT"): (1, "its own temporary"),
    (
        "install/uninstall.sh",
        '[[ ${#ids[@]} -eq 0 ]] || docker volume rm "${ids[@]}" > /dev/null',
    ): (1, "uninstall --delete-data, confirmed, on an installation's own server only"),
    (
        "install/uninstall.sh",
        '[[ ${#ids[@]} -eq 0 ]] || docker image rm -f "${ids[@]}" > /dev/null 2>&1 || true',
    ): (1, "uninstall --delete-data, as above"),
    ("install/uninstall.sh", 'rm -rf -- "$AAP_ROOT"'): (1, "uninstall --delete-data, as above"),
}


def test_every_deletion_of_the_host_scripts_is_reviewed() -> None:
    found: Counter[tuple[str, str]] = Counter()
    for path in sorted([*(ROOT / "deploy").rglob("*.sh"), *(ROOT / "install").glob("*.sh")]):
        for line in path.read_text().splitlines():
            text = line.strip()
            if not text.startswith("#") and DELETION.search(text):
                found[(str(path.relative_to(ROOT)), text)] += 1
    reviewed = Counter({key: count for key, (count, _) in REVIEWED.items()})
    new = found - reviewed
    gone = reviewed - found
    assert not new, f"review these deletions, then list them with a reason: {sorted(new)}"
    assert not gone, f"listed deletions no longer in the scripts: {sorted(gone)}"

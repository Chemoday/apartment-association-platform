"""The files a version is published with, next to its archive, for the stub servers of the tests.

The installer checks `SHA256SUMS` and reads the image digest from `release.json` before it
unpacks a version (docs/CONTRACT.md section 1), so a stub that serves an archive serves these too.
"""

import hashlib
import json
from pathlib import Path

DIGEST = "sha256:" + "d" * 64  # the image of every release the tests serve


def release_json(version: str, commit: str, digest: str | None = DIGEST) -> str:
    """As .github/scripts/build-release.sh writes it (the fields the installer reads)."""
    return (
        json.dumps(
            {
                "schema": 1,
                "version": version,
                "commit": commit,
                "image": {"ref": None, "digest": digest},
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def write_release_files(dist: Path, version: str, commit: str, digest: str | None = DIGEST) -> None:
    """release.json and SHA256SUMS next to dist/aap-release.tar.gz."""
    (dist / "release.json").write_text(release_json(version, commit, digest))
    sums = [
        f"{hashlib.sha256((dist / name).read_bytes()).hexdigest()}  {name}"
        for name in ("aap-release.tar.gz", "release.json")
    ]
    (dist / "SHA256SUMS").write_text("\n".join(sums) + "\n")


def curl_cases(archive: str, commit: str, digest: str = DIGEST) -> str:
    """Lines of a stub curl's `case "$url"`, for an archive (a shell-quoted path) of any version:
    release.json names the version of the URL and `commit`; SHA256SUMS matches both files."""
    body = release_json("@V@", commit, digest).replace("\n", "\\n").replace("@V@", "%s")
    return (
        f"  */releases/download/*/release.json) v=${{url%/*}}; printf '{body}' \"${{v##*/}}\" "
        '> "$out" ;;\n'
        f"  */releases/download/*/SHA256SUMS) v=${{url%/*}}; {{ "
        f'printf "%s  aap-release.tar.gz\\n" "$(sha256sum < {archive} | cut -c1-64)"; '
        f'printf "%s  release.json\\n" '
        f'"$(printf \'{body}\' "${{v##*/}}" | sha256sum | cut -c1-64)"; '
        '} > "$out" ;;\n'
    )

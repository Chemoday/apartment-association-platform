"""Versioned releases (docs/DEPLOYMENT.md "Versions and releases", epic E13 task R5b).

The release files are built from a throw-away git repository holding this checkout's deploy/ and
install/. The installer's functions are sourced into bash against a temporary AAP_ROOT with a stub
curl that serves those files, so nothing is downloaded and nothing on this machine is touched.
"""

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from tests.ops.release_files import DIGEST, write_release_files
from tests.ops.test_install import INSTALL, SAFE_ENV, answers, bash

REPO_ROOT = INSTALL.parent
BUILD = REPO_ROOT / ".github/scripts/build-release.sh"
WORKFLOW = REPO_ROOT / ".github/workflows/release.yml"
OLD = "b" * 40  # a release installed before


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """A repository with one commit of this checkout's deploy/ and install/."""
    repo = tmp_path_factory.mktemp("repo")
    for name in ("deploy", "install"):
        shutil.copytree(REPO_ROOT / name, repo / name, ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "README.md").write_text("not part of a release\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")
    return repo, _git(repo, "rev-parse", "HEAD")


def _build(
    repo: Path, out: Path, version: str, commit: str, **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(BUILD), version, commit, str(out)],
        cwd=repo,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


@pytest.fixture(scope="module")
def release(source: tuple[Path, str], tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo, commit = source
    out = tmp_path_factory.mktemp("dist")
    result = _build(repo, out, "v0.3.0", commit, IMAGE_DIGEST=DIGEST)
    assert result.returncode == 0, result.stderr
    return out


# --- build-release.sh ----------------------------------------------------------------------------


def test_the_release_holds_deploy_install_and_its_version(
    release: Path, source: tuple[Path, str]
) -> None:
    _, commit = source
    with tarfile.open(release / "aap-release.tar.gz") as archive:
        names = archive.getnames()
        version = archive.extractfile("aap-v0.3.0/VERSION").read().decode()  # type: ignore[union-attr]
        members = archive.getmembers()

    assert version == f"VERSION=v0.3.0\nCOMMIT={commit}\n"
    tops = {name.split("/")[1] for name in names if "/" in name}
    assert tops == {"deploy", "install", "VERSION", "release.json"}
    # The files of the project's own VPS are no part of an install.
    assert not any(
        n.startswith(("aap-v0.3.0/deploy/hosts", "aap-v0.3.0/deploy/HOST_")) for n in names
    )
    assert all(name.startswith("aap-v0.3.0") for name in names)
    assert "aap-v0.3.0/deploy/deploy.sh" in names
    assert "aap-v0.3.0/deploy/edge/site.caddy" in names  # the edge site (docs/CONTRACT.md 1)
    assert all(m.uid == 0 and m.gid == 0 and not m.uname for m in members)


def test_the_installer_of_a_release_differs_only_by_its_version(release: Path) -> None:
    baked = (release / "install.sh").read_text().splitlines()
    original = (INSTALL / "install.sh").read_text().splitlines()

    changed = [(a, b) for a, b in zip(original, baked, strict=True) if a != b]
    assert changed == [('RELEASE_VERSION=""', 'RELEASE_VERSION="v0.3.0"')]
    with tarfile.open(release / "aap-release.tar.gz") as archive:
        inner = archive.extractfile("aap-v0.3.0/install/install.sh").read().decode()  # type: ignore[union-attr]
    assert inner == (release / "install.sh").read_text()
    assert os.access(release / "install.sh", os.X_OK)


def test_the_same_commit_builds_the_same_archive(
    release: Path, source: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = source
    assert _build(repo, tmp_path, "v0.3.0", commit, IMAGE_DIGEST=DIGEST).returncode == 0

    assert (tmp_path / "aap-release.tar.gz").read_bytes() == (
        release / "aap-release.tar.gz"
    ).read_bytes()


def test_the_release_holds_only_committed_files(source: tuple[Path, str], tmp_path: Path) -> None:
    repo, commit = source
    (repo / "deploy/uncommitted.env").write_text("SECRET=1\n")
    try:
        assert _build(repo, tmp_path, "v0.3.1", commit).returncode == 0
    finally:
        (repo / "deploy/uncommitted.env").unlink()

    with tarfile.open(tmp_path / "aap-release.tar.gz") as archive:
        assert not any(name.endswith("uncommitted.env") for name in archive.getnames())


@pytest.mark.parametrize(
    ("version", "commit"),
    [
        ("0.3.0", None),
        ("v0.3", None),
        ("v01.2.3", None),
        ("v0.3.0-rc1", None),
        ("v0.3.0", "abc"),
        ("v0.3.0", "c" * 40),
    ],
)
def test_a_bad_version_or_commit_builds_nothing(
    source: tuple[Path, str], tmp_path: Path, version: str, commit: str | None
) -> None:
    repo, head = source
    out = tmp_path / "dist"

    result = _build(repo, out, version, commit or head)

    assert result.returncode != 0
    assert not out.exists()


# --- The release workflow ------------------------------------------------------------------------


def test_the_workflow_runs_on_version_tags_and_keeps_the_tag_out_of_its_scripts() -> None:
    text = WORKFLOW.read_text()
    workflow = yaml.safe_load(text)

    assert workflow[True] == {"push": {"tags": ["v*"]}}  # YAML reads the key `on` as true
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["release"]["permissions"] == {
        "contents": "write",
        "packages": "write",
        "id-token": "write",  # keyless signing (E17 H8)
        "attestations": "read",  # the provenance CI attested
    }
    assert "build-release.sh" in text
    assert "imagetools create" in text  # the image CI built, never a rebuild
    assert "docker/build-push-action" not in text
    release = workflow["jobs"]["release"]
    assert "GH_TOKEN" not in release["env"]  # only the steps that call GitHub get the token
    assert release["steps"][0]["with"]["persist-credentials"] is False
    assert "git tag --points-at" in text  # one version per commit
    # The tag name reaches the shell only through the environment, after its check.
    scripts = [step["run"] for step in workflow["jobs"]["release"]["steps"] if "run" in step]
    assert len(scripts) == 8
    for script in scripts:
        assert "${{" not in script


def test_the_workflow_compares_only_with_published_releases() -> None:
    """A draft or tag of a failed run never blocks its re-run (docs/DEPLOYMENT.md)."""
    text = WORKFLOW.read_text()

    assert '$1 == "false"' in text  # published: not a draft
    assert "-X DELETE" in text  # a draft by its id: the tag stays
    assert "gh release delete" not in text  # by tag it finds no draft, and could take the tag


# --- The installer: which release ----------------------------------------------------------------


def _curl(tmp_path: Path, release: Path, latest: str = "v0.3.0") -> dict[str, str]:
    """A stub curl: the GitHub API's latest release, and the files of `release` by name."""
    bin_dir = tmp_path / "curl-bin"
    bin_dir.mkdir(exist_ok=True)
    curl = bin_dir / "curl"
    files = shlex.quote(str(release))
    curl.write_text(
        "#!/bin/sh\nout='' url=''\n"
        'while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift 2 ;; -H) shift 2 ;; -*) shift ;; '
        '*) url=$1; shift ;; esac; done\n'
        f'echo "$url" >> {shlex.quote(str(tmp_path / "curl.calls"))}\n'
        'case "$url" in\n'
        f'  */releases/latest) printf \'{{"url": "x", "tag_name": "%s"}}\\n\' {latest} ;;\n'
        f'  */releases/download/*/*) cat {files}/"${{url##*/}}" > "$out" || exit 22 ;;\n'
        "  *) exit 22 ;;\n"
        "esac\n"
    )  # fmt: skip
    curl.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}


def _installed(root: Path, sha: str, version: str | None) -> None:
    """An installation that runs `sha` (of `version`, or of a commit)."""
    (root / "site").mkdir(parents=True, exist_ok=True)
    (root / "site/settings.env").write_text("SITE_HOST=kyhistu.example.ee\nSITE_MODE=real\n")
    (root / "site/current_sha").write_text(f"{sha}\n")
    release = root / "releases" / sha
    (release / "deploy").mkdir(parents=True, exist_ok=True)
    (release / "install").mkdir(exist_ok=True)
    (release / "deploy/deploy.sh").write_text("#\n")
    (release / "install/install.sh").write_text("#\n")
    if version:
        (release / "VERSION").write_text(f"VERSION={version}\nCOMMIT={sha}\n")


def test_a_fresh_install_takes_the_latest_version(tmp_path: Path, release: Path) -> None:
    result = bash(
        tmp_path / "aap",
        'load_previous; resolve_release; echo "version=$A_VERSION ref=$REF"',
        **_curl(tmp_path, release, latest="v0.4.1"),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "version=v0.4.1 ref="


def test_the_installer_of_a_release_installs_its_own_version(tmp_path: Path, release: Path) -> None:
    script = shlex.quote(str(release / "install.sh"))
    result = subprocess.run(
        ["bash", "-c", f"source {script}; load_previous; resolve_release; echo $A_VERSION"],
        env={**SAFE_ENV, **_curl(tmp_path, release, latest="v9.9.9"), "AAP_ROOT": str(tmp_path)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "v0.3.0"
    assert not (tmp_path / "curl.calls").exists()  # no need to ask GitHub


def _baked(tmp_path: Path, release: Path, root: Path, body: str) -> subprocess.CompletedProcess:
    """Run `body` after sourcing the installer of the release (v0.3.0)."""
    script = shlex.quote(str(release / "install.sh"))
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {script}; {body}"],
        env={**SAFE_ENV, **_curl(tmp_path, release), "AAP_ROOT": str(root)},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("installed", ["v0.2.0", None])
def test_an_installer_of_another_version_keeps_the_installed_one_and_says_how_to_change_it(
    tmp_path: Path, release: Path, installed: str | None
) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, installed)

    result = _baked(tmp_path, release, root, 'load_previous; resolve_release; echo "ref=$REF"')

    assert result.returncode == 0, result.stderr
    assert f"ref={OLD}" in result.stdout
    assert "this installer is of v0.3.0" in result.stdout
    assert "update.sh v0.3.0" in result.stdout


def test_the_installer_of_the_installed_version_re_runs_quietly(
    tmp_path: Path, release: Path
) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.3.0")

    result = _baked(tmp_path, release, root, "load_previous; resolve_release")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_bin_gets_the_new_scripts_only_after_a_healthy_deploy(tmp_path: Path) -> None:
    """After a failed update rolled back, bin/install.sh is still the installer that runs."""
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")
    new = "c" * 40
    _installed(root, new, "v0.3.0")
    (root / "site/current_sha").write_text(f"{OLD}\n")
    for sha, mark in ((OLD, "old"), (new, "new")):
        for name in ("install.sh", "update.sh", "uninstall.sh"):
            (root / "releases" / sha / "install" / name).write_text(f"# {mark}\n")
    (root / "bin").mkdir()
    (root / "bin/install.sh").write_text("# old\n")
    layout = f"load_previous; {answers()}; APP_UID=$(id -u); REF={new}; write_layout"

    assert bash(root, layout).returncode == 0
    assert (root / "bin/install.sh").read_text() == "# old\n"

    assert bash(root, f"REF={new}; install_bin").returncode == 0
    assert (root / "bin/install.sh").read_text() == "# new\n"


def test_main_copies_the_scripts_after_the_deploy() -> None:
    source = (INSTALL / "install.sh").read_text()
    main = source[source.index("\nmain() {") :]

    assert main.index("    deploy_release\n") < main.index("    install_bin\n")


def test_the_first_install_gets_its_scripts_before_the_deploy(tmp_path: Path) -> None:
    """uninstall.sh must be there even when the first deploy fails."""
    root = tmp_path / "aap"
    release = root / "releases" / OLD / "install"
    release.mkdir(parents=True)
    for name in ("install.sh", "update.sh", "uninstall.sh"):
        (release / name).write_text("#\n")

    result = bash(root, f"{answers()}; APP_UID=$(id -u); REF={OLD}; write_layout")

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (root / "bin").iterdir()) == [
        "install.sh",
        "uninstall.sh",
        "update.sh",
    ]


def test_a_re_run_keeps_the_installed_release(tmp_path: Path, release: Path) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")

    result = bash(
        root,
        'load_previous; resolve_release; echo "version=$A_VERSION ref=$REF"',
        **_curl(tmp_path, release),
    )

    assert result.stdout.strip() == f"version= ref={OLD}"


def test_no_release_at_all_stops_with_a_hint(tmp_path: Path, release: Path) -> None:
    result = bash(
        tmp_path / "aap", "load_previous; resolve_release", **_curl(tmp_path, release, latest="")
    )

    assert result.returncode == 1
    assert "give a version such as" in result.stderr


def test_a_version_is_downloaded_into_the_release_of_its_commit(
    tmp_path: Path, release: Path, source: tuple[Path, str]
) -> None:
    _, commit = source
    root = tmp_path / "aap"

    result = bash(
        root,
        'A_VERSION=v0.3.0; fetch_release; echo "$REF $(release_version "$REF")"',
        **_curl(tmp_path, release),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-2:] == [commit, "v0.3.0"]
    kept = sorted(p.name for p in (root / "releases" / commit).iterdir())
    assert kept == ["IMAGE_DIGEST", "VERSION", "deploy", "install", "release.json"]
    assert (root / "releases" / commit / "IMAGE_DIGEST").read_text() == f"{DIGEST}\n"
    assert [p.name for p in (root / "releases").iterdir()] == [commit]  # no .incoming left


def test_an_archive_of_another_version_is_refused_and_leaves_nothing(
    tmp_path: Path, release: Path
) -> None:
    root = tmp_path / "aap"

    result = bash(root, "A_VERSION=v0.3.5; fetch_release", **_curl(tmp_path, release))

    assert result.returncode == 1
    assert "not a release of that version" in result.stderr
    assert list((root / "releases").iterdir()) == []


def test_an_archive_without_its_version_file_is_refused(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    with tarfile.open(dist / "aap-release.tar.gz", "w:gz") as archive:
        for name in ("aap-v0.3.0/deploy/deploy.sh", "aap-v0.3.0/install/install.sh"):
            info = tarfile.TarInfo(name)
            info.size = 2
            archive.addfile(info, io.BytesIO(b"#\n"))
    write_release_files(dist, "v0.3.0", "c" * 40)
    root = tmp_path / "aap"

    result = bash(root, "A_VERSION=v0.3.0; fetch_release", **_curl(tmp_path, dist))

    assert result.returncode == 1
    assert list((root / "releases").iterdir()) == []


# --- The installer: checked files and the image by digest (audit H-1) ---------------------------


def _dist(release: Path, tmp_path: Path) -> Path:
    """A copy of the release files, to change one of them."""
    return Path(shutil.copytree(release, tmp_path / "dist"))


@pytest.mark.parametrize("change", ["archive", "release.json", "archive unlisted", "no SHA256SUMS"])
def test_a_version_whose_files_fail_its_checksums_is_refused_before_unpacking(
    tmp_path: Path, release: Path, change: str
) -> None:
    dist = _dist(release, tmp_path)
    if change == "archive":
        with (dist / "aap-release.tar.gz").open("ab") as archive:
            archive.write(b"\0")
    elif change == "release.json":
        (dist / "release.json").write_text(
            (dist / "release.json").read_text().replace(DIGEST[7:], "e" * 64)
        )
    elif change == "archive unlisted":
        sums = (dist / "SHA256SUMS").read_text().splitlines()
        (dist / "SHA256SUMS").write_text(
            "".join(f"{line}\n" for line in sums if "aap-release" not in line)
        )
    else:
        (dist / "SHA256SUMS").unlink()
    root = tmp_path / "aap"

    result = bash(root, "A_VERSION=v0.3.0; fetch_release", **_curl(tmp_path, dist))

    assert result.returncode == 1
    expected = "cannot download" if change == "no SHA256SUMS" else "do not match its SHA256SUMS"
    assert expected in result.stderr
    assert list((root / "releases").iterdir()) == []


@pytest.mark.parametrize(
    ("version", "commit", "digest"),
    [
        ("v0.3.1", None, DIGEST),
        ("v0.3.0", "f" * 40, DIGEST),
        ("v0.3.0", None, None),  # a release.json without the image's digest
        ("v0.3.0", None, "sha256:" + "D" * 64),
        ("v0.3.0", None, "latest"),
    ],
)
def test_a_version_whose_release_json_does_not_describe_it_is_refused(
    tmp_path: Path,
    release: Path,
    source: tuple[Path, str],
    version: str,
    commit: str | None,
    digest: str | None,
) -> None:
    dist = _dist(release, tmp_path)
    write_release_files(dist, version, commit or source[1], digest)
    root = tmp_path / "aap"

    result = bash(root, "A_VERSION=v0.3.0; fetch_release", **_curl(tmp_path, dist))

    assert result.returncode == 1
    expected = "does not describe that version" if digest == DIGEST else "names no image digest"
    assert f"release.json of v0.3.0 {expected}" in result.stderr
    assert list((root / "releases").iterdir()) == []


def test_a_release_a_stopped_run_left_aside_is_put_back(tmp_path: Path, release: Path) -> None:
    """Review N5: stopped between its two renames, a run left the release only aside."""
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")
    (root / "releases" / OLD / "IMAGE_DIGEST").write_text(f"{DIGEST}\n")
    aside = root / "releases" / f".replaced.{OLD}.4242"
    (root / "releases" / OLD).rename(aside)

    result = bash(root, f"REF={OLD}; fetch_release", **_curl(tmp_path, release))

    assert result.returncode == 0, result.stderr
    assert (root / "releases" / OLD / "IMAGE_DIGEST").read_text() == f"{DIGEST}\n"
    assert not aside.exists()
    assert not (tmp_path / "curl.calls").exists()  # nothing downloaded again


def test_a_placed_version_without_its_digest_is_downloaded_again(
    tmp_path: Path, release: Path, source: tuple[Path, str]
) -> None:
    _, commit = source
    root = tmp_path / "aap"
    _installed(root, commit, "v0.3.0")  # placed before the digest was kept

    result = bash(root, f"REF={commit}; fetch_release", **_curl(tmp_path, release))

    assert result.returncode == 0, result.stderr
    assert (root / "releases" / commit / "IMAGE_DIGEST").read_text() == f"{DIGEST}\n"


STUB_DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_CALLS"
case "$1 $2 $3" in
    "image inspect --format") printf '%s\\n' "$REPO_DIGESTS" ;;
    "image inspect "*) [ -n "${HAVE_IMAGE:-}" ] && [ "$3" = "$HAVE_IMAGE" ] || exit 1 ;;
esac
exit 0
"""


def _pull(tmp_path: Path, root: Path, body: str, **env: str) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "docker-bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(STUB_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    return bash(
        root,
        f'{body}; pull_image; echo "pinned=$IMAGE_PINNED"',
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        DOCKER_CALLS=str(tmp_path / "docker.calls"),
        **env,
    )


IMAGE = "ghcr.io/chemoday/apartment-association-platform"


def test_a_version_runs_its_image_by_the_digest_of_its_release(tmp_path: Path) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")
    (root / "releases" / OLD / "IMAGE_DIGEST").write_text(f"{DIGEST}\n")

    result = _pull(tmp_path, root, f"REF={OLD}; VERSION=v0.2.0")

    assert result.returncode == 0, result.stderr
    assert f"pinned={IMAGE}@{DIGEST}" in result.stdout
    calls = (tmp_path / "docker.calls").read_text().splitlines()
    assert f"pull --quiet {IMAGE}@{DIGEST}" in calls
    assert f"tag {IMAGE}@{DIGEST} {IMAGE}:{OLD}" in calls  # for cleanup.sh and the backups
    assert not any(line.startswith("pull") and f"{IMAGE}:" in line for line in calls)


def test_a_version_without_its_digest_never_falls_back_to_the_tag(tmp_path: Path) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")

    result = _pull(tmp_path, root, f"REF={OLD}; VERSION=v0.2.0")

    assert result.returncode == 1
    assert "has no image digest" in result.stderr
    assert not (tmp_path / "docker.calls").exists()


def test_a_commit_keeps_the_digest_of_its_first_pull(tmp_path: Path) -> None:
    """A commit (for testing) has no release.json: later runs use what the first one pulled."""
    root = tmp_path / "aap"
    _installed(root, OLD, None)

    first = _pull(
        tmp_path,
        root,
        f"REF={OLD}",
        REPO_DIGESTS=f"ghcr.io/other/image@sha256:{'0' * 64}\n{IMAGE}@{DIGEST}",
    )
    again = _pull(tmp_path, root, f"REF={OLD}", HAVE_IMAGE=f"{IMAGE}@{DIGEST}")

    assert first.returncode == 0, first.stderr
    assert (root / "releases" / OLD / "IMAGE_DIGEST").read_text() == f"{DIGEST}\n"
    assert f"pinned={IMAGE}@{DIGEST}" in again.stdout
    calls = (tmp_path / "docker.calls").read_text().splitlines()
    assert [line for line in calls if line.startswith("pull")] == [f"pull --quiet {IMAGE}:{OLD}"]


@pytest.mark.parametrize(
    ("installed", "target", "allow", "refused"),
    [
        ("v0.3.0", "v0.2.9", False, True),
        ("v0.10.0", "v0.9.0", False, True),  # compared as versions, not as text
        ("v0.3.0", "v0.2.9", True, False),
        ("v0.3.0", "v0.3.0", False, False),
        ("v0.3.0", "v0.4.0", False, False),
        ("v0.9.0", "v0.10.0", False, False),
        (None, "v0.1.0", False, False),  # a commit runs: not compared
    ],
)
def test_a_version_below_the_installed_one_needs_allow_downgrade(
    tmp_path: Path, installed: str | None, target: str, allow: bool, refused: bool
) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, installed)

    result = bash(
        root, f"load_previous; ALLOW_DOWNGRADE={str(allow).lower()}; check_forward {target}"
    )

    assert result.returncode == (1 if refused else 0), result.stderr
    if refused:
        assert "--allow-downgrade" in result.stderr


# --- update.sh -----------------------------------------------------------------------------------


def _update(tmp_path: Path, root: Path, env: dict[str, str], *args: str):
    (root / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy(INSTALL / "install.sh", root / "bin/install.sh")
    return subprocess.run(
        ["bash", str(INSTALL / "update.sh"), *args],
        env={**SAFE_ENV, **env, "AAP_ROOT": str(root)},
        capture_output=True,
        text=True,
    )


def test_update_runs_the_installer_of_the_new_release(
    tmp_path: Path, source: tuple[Path, str]
) -> None:
    """The archive's own installer runs, without questions, on the release of its commit."""
    _, commit = source
    dist = tmp_path / "dist"
    dist.mkdir()
    with tarfile.open(dist / "aap-release.tar.gz", "w:gz") as archive:
        files = {
            "aap-v0.3.0/VERSION": f"VERSION=v0.3.0\nCOMMIT={commit}\n",
            "aap-v0.3.0/deploy/deploy.sh": "#\n",
            "aap-v0.3.0/install/install.sh": 'echo "next installer: $* as $AAP_RUN_KIND"\n',
        }
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    write_release_files(dist, "v0.3.0", commit)
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.2.0")

    result = _update(tmp_path, root, _curl(tmp_path, dist, latest="v0.3.0"))

    assert result.returncode == 0, result.stderr
    assert f"next installer: --yes --ref {commit} as update" in result.stdout
    assert (root / f"releases/{commit}/VERSION").exists()


def test_update_to_the_running_version_does_nothing(tmp_path: Path, release: Path) -> None:
    root = tmp_path / "aap"
    env = _curl(tmp_path, release)
    first = bash(root, "A_VERSION=v0.3.0; fetch_release; echo $REF", **env)
    commit = first.stdout.split()[-1]
    _installed(root, commit, "v0.3.0")

    result = _update(tmp_path, root, env, "v0.3.0")

    assert result.returncode == 0, result.stderr
    assert "runs v0.3.0 already" in result.stdout
    assert (
        (root / "install.log")
        .read_text()
        .splitlines()[-1]
        .endswith(f"update nothing to do sha={commit}")
    )


def test_update_refuses_an_older_version_before_downloading_it(
    tmp_path: Path, release: Path
) -> None:
    root = tmp_path / "aap"
    _installed(root, OLD, "v0.4.0")

    result = _update(tmp_path, root, _curl(tmp_path, release), "v0.3.0")

    assert result.returncode == 1
    assert "older than the installed v0.4.0" in result.stderr
    assert not (tmp_path / "curl.calls").exists()


def test_a_release_is_unpacked_with_root_s_own_owners_and_modes() -> None:
    """As root, tar would keep the owners and modes (a setuid bit too) of the archive."""
    source = (INSTALL / "install.sh").read_text()

    assert "UNTAR=(tar --no-same-owner --no-same-permissions)" in source
    assert source.count('"${UNTAR[@]}" -xzf') == 3
    assert "tar -xzf" not in source
    assert source.count('--max-filesize "$MAX_DOWNLOAD_BYTES"') == 2


def test_a_release_describes_itself_and_lists_its_checksums(
    release: Path, source: tuple[Path, str]
) -> None:
    """Epic E17 H8, docs/CONTRACT.md: release.json and SHA256SUMS."""
    _, commit = source
    contract = json.loads((release / "release.json").read_text())
    assert contract == {
        "schema": 1,
        "version": "v0.3.0",
        "commit": commit,
        "image": {"ref": None, "digest": DIGEST},  # given by the workflow
        "requires": {"docker_engine": "25", "compose": "2.20.2", "arch": ["amd64"]},
        "migrations": {"head": None},  # the test repository has no migrations
    }
    with tarfile.open(release / "aap-release.tar.gz") as archive:
        inner = archive.extractfile("aap-v0.3.0/release.json").read().decode()  # type: ignore[union-attr]
    assert inner == (release / "release.json").read_text()
    sums = subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS"], cwd=release, capture_output=True, text=True
    )
    assert sums.returncode == 0, sums.stdout + sums.stderr
    assert sorted(
        line.split()[1] for line in (release / "SHA256SUMS").read_text().splitlines()
    ) == [
        "aap-release.tar.gz",
        "install.sh",
        "release.json",
    ]


def test_the_migration_head_and_the_image_come_into_release_json(tmp_path: Path) -> None:
    out = tmp_path / "dist"
    result = subprocess.run(
        ["bash", str(BUILD), "v9.9.9", _git(REPO_ROOT, "rev-parse", "HEAD"), str(out)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "IMAGE_REF": "ghcr.io/example/aap:v9.9.9",
            "IMAGE_DIGEST": "sha256:" + "a" * 64,
        },
    )
    assert result.returncode == 0, result.stderr
    contract = json.loads((out / "release.json").read_text())
    assert contract["image"] == {
        "ref": "ghcr.io/example/aap:v9.9.9",
        "digest": "sha256:" + "a" * 64,
    }
    heads = sorted(
        path.name.split("_")[0] for path in (REPO_ROOT / "alembic" / "versions").glob("*.py")
    )
    assert contract["migrations"]["head"] == heads[-1]


def test_the_release_checks_the_ci_attestation_signs_and_actions_are_pinned() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    job = workflow["jobs"]["release"]
    assert job["permissions"]["id-token"] == "write"
    assert job["permissions"]["attestations"] == "read"
    steps = job["steps"]
    uses = [step.get("uses", "") for step in steps]
    pinned = re.compile(r"^[\w-]+/[\w-]+@[0-9a-f]{40}$")  # by commit, in a job that can sign
    cosign = next(u for u in uses if u.startswith("sigstore/cosign-installer@"))
    assert pinned.match(cosign)
    # The build provenance is attested by CI, which builds the image, never by the release.
    assert not any("attest-build-provenance" in u for u in uses)
    ci = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["image"]
    assert ci["permissions"]["attestations"] == "write" and ci["permissions"]["id-token"] == "write"
    attest = next(s for s in ci["steps"] if "attest-build-provenance" in s.get("uses", ""))
    assert pinned.match(attest["uses"])
    assert attest["with"]["subject-digest"] == "${{ steps.build.outputs.digest }}"
    runs = "\n".join(step.get("run", "") for step in steps)
    assert 'cosign sign --yes "$IMAGE@$DIGEST"' in runs
    assert runs.index("gh attestation verify") < runs.index("cosign sign")
    # Made by CI on main for this very commit: not by a branch that changed ci.yml.
    assert '--source-digest "$COMMIT" --source-ref refs/heads/main' in runs
    verify = next(step for step in steps if "gh attestation verify" in step.get("run", ""))
    assert verify["env"]["COMMIT"] == "${{ steps.check.outputs.commit }}"
    assert '"$IMAGE:$COMMIT"' in runs and "is not the image of" in runs
    assert "dist/release.json dist/SHA256SUMS" in runs
    build = next(step for step in steps if step.get("name") == "Build the release files")
    assert set(build["env"]) >= {"IMAGE", "IMAGE_DIGEST"}
    assert build["run"].startswith('IMAGE_REF="$IMAGE:$VERSION" ')


def test_a_release_with_more_than_one_migration_head_is_not_built(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / "deploy", repo / "deploy")
    shutil.copytree(REPO_ROOT / "install", repo / "install")
    versions = repo / "alembic" / "versions"
    versions.mkdir(parents=True)
    for name in ("001", "002"):  # two branches from nothing: two heads
        (versions / f"{name}_x.py").write_text(f'revision = "{name}"\ndown_revision = None\n')
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "c")

    result = _build(repo, tmp_path / "out", "v0.3.0", _git(repo, "rev-parse", "HEAD"))

    assert result.returncode == 1
    assert "not exactly one" in result.stderr


def test_every_action_of_every_workflow_is_pinned_by_commit() -> None:
    """A tag can be moved to other code; the jobs hold registry, signing and sync tokens (audit
    H-2). Local reusable workflows (`./.github/...`) are this repository's own."""
    pinned = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
    unpinned = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        for line in path.read_text().splitlines():
            match = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./") and not pinned.match(match.group(1)):
                unpinned.append(f"{path.name}: {match.group(1)}")
    assert unpinned == []

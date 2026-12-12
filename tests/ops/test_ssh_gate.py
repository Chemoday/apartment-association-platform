"""The SSH gate of the CI deploy key (deploy/ssh-gate.sh, docs/DEPLOYMENT.md "Pipeline").

What runs on the project's host comes from main: the head of a pull request brings only its image
and runs with deploy/ of the newest commit of main. The gate runs against a temporary /opt/aap,
a stub curl that answers for GitHub, and release archives whose deploy.sh only says who it is.
"""

import fcntl
import io
import json
import os
import shlex
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

GATE = Path(__file__).resolve().parents[2] / "deploy" / "ssh-gate.sh"
REPO = "example/aap"
MAIN = "a" * 40  # the newest commit of main
ON_MAIN = "b" * 40  # an older commit of main
PR_HEAD = "c" * 40  # the head of an open pull request of the repository
STRANGER = "d" * 40  # neither (a fork's commit, for example)
DIGEST = "sha256:" + "1" * 64
OTHER_DIGEST = "sha256:" + "2" * 64


def _archive(path: Path, commit: str) -> None:
    """The source archive of `commit`: its deploy.sh prints where it came from and its args."""
    script = f'echo "deploy.sh of {commit} runs $1 $2"\n'.encode()
    with tarfile.open(path, "w:gz") as archive:
        for name, body in (
            (f"repo-{commit}/deploy/deploy.sh", script),
            (f"repo-{commit}/src/deploy/evil.sh", b"#\n"),
            (f"repo-{commit}/README.md", b"#\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))


@pytest.fixture
def gate(tmp_path: Path) -> dict:
    root = tmp_path / "aap"
    for name in ("dev", "prod", "releases"):
        (root / name).mkdir(parents=True)
    conf = tmp_path / "aap.conf"
    conf.write_text(f"AAP_ROOT={root}\nREPO={REPO}\nIMAGE=ghcr.io/{REPO}\n")
    archives = tmp_path / "archives"
    archives.mkdir()
    for commit in (MAIN, ON_MAIN, PR_HEAD, STRANGER):
        _archive(archives / f"{commit}.tar.gz", commit)
    api = tmp_path / "api"
    api.mkdir()
    (api / "main.json").write_text(json.dumps({"sha": MAIN}))
    for commit in (MAIN, ON_MAIN, PR_HEAD, STRANGER):
        status = "identical" if commit == MAIN else "behind" if commit == ON_MAIN else "diverged"
        (api / f"compare-{commit}.json").write_text(json.dumps({"status": status}))
        pulls = [
            {"state": "open", "head": {"sha": commit, "repo": {"full_name": REPO}}}
        ] if commit == PR_HEAD else []  # fmt: skip
        (api / f"pulls-{commit}.json").write_text(json.dumps(pulls))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    a, q = shlex.quote(str(api)), shlex.quote(str(archives))
    curl.write_text(
        "#!/bin/sh\nurl=''\n"
        'while [ $# -gt 0 ]; do case "$1" in -H) shift 2 ;; -*) shift ;; '
        '*) url=$1; shift ;; esac; done\n'
        'case "$url" in\n'
        f'  */commits/main) cat {a}/main.json ;;\n'
        f'  */compare/main...*) cat {a}/compare-"${{url##*...}}".json ;;\n'
        f'  */commits/*/pulls) c=${{url%/pulls}}; cat {a}/pulls-"${{c##*/}}".json ;;\n'
        f'  https://codeload.github.com/*/tar.gz/*) cat {q}/"${{url##*/}}".tar.gz ;;\n'
        "  *) exit 22 ;;\n"
        "esac\n"
    )  # fmt: skip
    curl.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "AAP_CONF": str(conf)}
    return {"root": root, "releases": root / "releases", "env": env}


def _run(gate: dict, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(GATE)],
        env={**gate["env"], "SSH_ORIGINAL_COMMAND": command},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def test_a_pull_request_head_runs_with_the_deploy_scripts_of_main(gate: dict) -> None:
    """Audit C-1: a branch never changes what the host executes."""
    result = _run(gate, f"deploy dev {PR_HEAD} {DIGEST}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"deploy.sh of {MAIN} runs dev {PR_HEAD}"
    release = gate["releases"] / PR_HEAD
    assert (release / "DEPLOY_FROM").read_text() == f"{MAIN}\n"
    assert (release / "IMAGE_DIGEST").read_text() == f"{DIGEST}\n"
    assert sorted(p.name for p in release.iterdir()) == ["DEPLOY_FROM", "IMAGE_DIGEST", "deploy"]


def test_scripts_a_pull_request_brought_before_this_rule_are_replaced(gate: dict) -> None:
    release = gate["releases"] / PR_HEAD
    (release / "deploy").mkdir(parents=True)
    (release / "deploy/deploy.sh").write_text("echo the branch's own script\n")

    result = _run(gate, f"deploy dev {PR_HEAD} {DIGEST}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"deploy.sh of {MAIN} runs dev {PR_HEAD}"
    # Replaced by renames, the old one moved aside and removed only then (review D9).
    assert sorted(p.name for p in gate["releases"].iterdir()) == [".deploy.lock", PR_HEAD]


def test_a_pull_request_head_gets_the_scripts_of_the_newest_main_each_time(gate: dict) -> None:
    release = gate["releases"] / PR_HEAD
    (release / "deploy").mkdir(parents=True)
    (release / "deploy/deploy.sh").write_text("echo main of yesterday\n")
    (release / "DEPLOY_FROM").write_text(f"{ON_MAIN}\n")

    result = _run(gate, f"deploy dev {PR_HEAD} {DIGEST}")

    assert result.stdout.strip() == f"deploy.sh of {MAIN} runs dev {PR_HEAD}"


def test_a_release_a_stopped_gate_left_aside_is_put_back(gate: dict) -> None:
    """Review N5: stopped between its two renames, the gate left the release only aside."""
    aside = gate["releases"] / f".replaced.{ON_MAIN}.4242"
    (aside / "deploy").mkdir(parents=True)
    (aside / "deploy/deploy.sh").write_text('echo "kept $2"\n')
    (aside / "DEPLOY_FROM").write_text(f"{ON_MAIN}\n")

    result = _run(gate, f"deploy dev {ON_MAIN} {DIGEST}")

    assert result.stdout.strip() == f"kept {ON_MAIN}"
    assert not aside.exists()


@pytest.mark.parametrize("commit", [MAIN, ON_MAIN])
def test_a_commit_of_main_runs_with_its_own_deploy_scripts(gate: dict, commit: str) -> None:
    result = _run(gate, f"deploy dev {commit} {DIGEST}")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"deploy.sh of {commit} runs dev {commit}"
    assert (gate["releases"] / commit / "DEPLOY_FROM").read_text() == f"{commit}\n"


def test_a_placed_release_of_main_is_reused(gate: dict) -> None:
    release = gate["releases"] / ON_MAIN
    (release / "deploy").mkdir(parents=True)
    (release / "deploy/deploy.sh").write_text('echo "kept $2"\n')
    (release / "DEPLOY_FROM").write_text(f"{ON_MAIN}\n")

    result = _run(gate, f"deploy dev {ON_MAIN} {DIGEST}")

    assert result.stdout.strip() == f"kept {ON_MAIN}"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (f"deploy dev {STRANGER} {DIGEST}", "neither on main nor an open PR head"),
        (f"deploy prod {PR_HEAD} {DIGEST}", "prod only runs commits on main"),
        (f"deploy dev {MAIN}", "usage: deploy"),  # a workflow from before the digest
        (f"deploy dev {MAIN} {MAIN}", "image digest must look like"),
        (f"deploy dev {MAIN} sha256:{'1' * 63}", "image digest must look like"),
        (f"deploy dev {MAIN} {DIGEST};id", "image digest must look like"),
        (f"deploy staging {MAIN} {DIGEST}", "unknown environment"),
        ("bash", "command not allowed"),
    ],
)
def test_the_gate_refuses(gate: dict, command: str, message: str) -> None:
    result = _run(gate, command)

    assert result.returncode == 2
    assert message in result.stderr
    assert list(gate["releases"].iterdir()) == []


def _dev_ran(gate: dict, *lines: str) -> None:
    (gate["root"] / "dev/history").write_text("".join(f"{line}\n" for line in lines))


def test_prod_runs_only_a_commit_dev_has_run(gate: dict) -> None:
    result = _run(gate, f"deploy prod {ON_MAIN} {DIGEST}")

    assert result.returncode == 2
    assert "never deployed to dev" in result.stderr


def test_prod_runs_the_image_dev_ran_and_no_other(gate: dict) -> None:
    _dev_ran(
        gate,
        f"2026-12-01T10:00:00Z {ON_MAIN} {OTHER_DIGEST}",
        f"2026-12-02T10:00:00Z {ON_MAIN} {DIGEST}",
    )

    refused = _run(gate, f"deploy prod {ON_MAIN} {OTHER_DIGEST}")
    accepted = _run(gate, f"deploy prod {ON_MAIN} {DIGEST}")

    assert refused.returncode == 2
    assert "promote only the image dev has run" in refused.stderr
    assert accepted.returncode == 0, accepted.stderr
    assert accepted.stdout.strip() == f"deploy.sh of {ON_MAIN} runs prod {ON_MAIN}"


def test_a_dev_history_from_before_the_digest_still_promotes(gate: dict) -> None:
    _dev_ran(gate, f"2026-11-01T10:00:00Z {ON_MAIN}")

    result = _run(gate, f"deploy prod {ON_MAIN} {DIGEST}")

    assert result.returncode == 0, result.stderr


# --- The deploy workflow ------------------------------------------------------------------------

WORKFLOWS = GATE.parents[1] / ".github" / "workflows"


def test_ci_hands_the_digest_it_built_to_every_deploy() -> None:
    ci = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    assert ci["jobs"]["image"]["outputs"]["digest"] == "${{ steps.build.outputs.digest }}"
    for name in ("deploy-dev", "deploy-preview"):
        job = ci["jobs"][name]
        assert job["with"]["image_digest"] == "${{ needs.image.outputs.digest }}"
        # The reusable workflow may hold no more than its caller grants.
        assert job["permissions"]["attestations"] == "read"


def test_every_deploy_but_a_preview_runs_only_an_image_ci_attested_on_main() -> None:
    deploy = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())
    steps = deploy["jobs"]["deploy"]["steps"]
    resolve = next(step for step in steps if step.get("id") == "image")
    assert "gh attestation verify" in resolve["run"]
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/ci.yml"' in resolve["run"]
    assert '--source-digest "$IMAGE_TAG" --source-ref refs/heads/main' in resolve["run"]
    # Review F2: also a digest given by hand; only a pull request's preview on dev is exempt.
    assert '[[ "$TARGET_ENV" == prod || "$EVENT" != pull_request ]]' in resolve["run"]
    assert resolve["env"]["EVENT"] == "${{ github.event_name }}"
    ssh = next(step for step in steps if "ssh -i" in step.get("run", ""))
    assert ssh["env"]["DIGEST"] == "${{ steps.image.outputs.digest }}"
    assert '"deploy ${TARGET_ENV} ${IMAGE_TAG} ${DIGEST}"' in ssh["run"]


# --- The transition on the host (bootstrap.sh) --------------------------------------------------
#
# The rule every test here holds (review D1, D2, D12): whatever GitHub answers, every live
# release (the current or previous of an environment) still exists afterwards, with a deploy/.

PREVIOUS = "e" * 40  # dev's previous release: a pull request's head from before the change
SOURCE = "f" * 40  # the commit of main bootstrap.sh runs from
COMPARE = {
    SOURCE: (200, '{"status": "identical"}'),
    ON_MAIN: (200, '{"status": "behind"}'),
    PR_HEAD: (200, '{"status": "diverged"}'),
    PREVIOUS: (404, '{"message": "Not Found"}'),
}


@pytest.fixture
def old_host(tmp_path: Path) -> Path:
    """Prod runs ON_MAIN, dev runs PR_HEAD after PREVIOUS: all placed before DEPLOY_FROM, with
    the branch's own scripts. STRANGER is an old release no environment needs any more."""
    root = tmp_path / "aap"
    for env_name, current, previous in (("prod", ON_MAIN, None), ("dev", PR_HEAD, PREVIOUS)):
        (root / env_name).mkdir(parents=True)
        (root / env_name / "current_sha").write_text(f"{current}\n")
        if previous:
            (root / env_name / "previous_sha").write_text(f"{previous}\n")
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS, STRANGER):
        (root / "releases" / sha / "deploy").mkdir(parents=True)
        (root / "releases" / sha / "deploy" / "deploy.sh").write_text(
            f"echo own scripts of {sha}\n"
        )
    old = 1_000_000_000  # 2001: changed long ago, so only the state files make a release live
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS, STRANGER):
        os.utime(root / "releases" / sha, (old, old))
    (root / "releases" / MAIN).symlink_to(root / "prod")  # a link is never followed
    (root / "releases" / ".deploy.lock").touch()
    return root


def _mark(
    tmp_path: Path,
    root: Path,
    answers: dict[str, tuple[int, str]],
    source: str = SOURCE,
    **env: str,
) -> subprocess.CompletedProcess[str]:
    """mark_releases of bootstrap.sh with its helpers; GitHub answers `answers[sha]`."""
    bootstrap = (GATE.parent / "bootstrap.sh").read_text()
    start = bootstrap.index("mark_stop() {")
    functions = bootstrap[
        start : bootstrap.index("\n}\n", bootstrap.index("mark_releases() {")) + 3
    ]
    here = tmp_path / "main-deploy"
    here.mkdir(exist_ok=True)
    (here / "deploy.sh").write_text(f"echo scripts of main {source}\n")
    bin_dir = tmp_path / "bootstrap-bin"
    bin_dir.mkdir(exist_ok=True)
    cases = "".join(
        f"  *...{sha}) printf '%s' {shlex.quote(body)} > \"$out\"; echo {code} ;;\n"
        for sha, (code, body) in answers.items()
    )
    calls = tmp_path / "github.calls"
    (bin_dir / "curl").write_text(
        "#!/bin/sh\nout='' url=''\n"
        'while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift 2 ;; '
        "-w|-H|--retry|--max-time) shift 2 ;; -*) shift ;; *) url=$1; shift ;; esac; done\n"
        f'echo "$url" >> {calls}\n'
        f'case "$url" in\n{cases}  *) echo 000; exit 7 ;;\nesac\n'
    )
    (bin_dir / "chown").write_text("#!/bin/sh\nexit 0\n")
    # No container runs from an old release; Docker answers (when it cannot, all is live).
    (bin_dir / "docker").write_text("#!/bin/sh\nexit 0\n")
    for tool in ("curl", "chown", "docker"):
        (bin_dir / tool).chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f"source {shlex.quote(str(GATE.parent / 'releases.sh'))}\n"
        'log() { echo "$*"; }\n'
        f"{functions}\nmark_releases\n"
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "AAP_ROOT": str(root),
            "REPO": REPO,
            "HERE": str(here),
            "SOURCE_SHA": source,
            **env,
        },
        capture_output=True,
        text=True,
    )


def _live_releases_intact(root: Path) -> None:
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS):
        assert (root / "releases" / sha / "deploy" / "deploy.sh").is_file(), sha
    assert (root / "prod" / "current_sha").read_text() == f"{ON_MAIN}\n"  # the link's target


def test_bootstrap_marks_live_releases_of_main_and_gives_others_the_scripts_of_main(
    tmp_path: Path, old_host: Path
) -> None:
    result = _mark(tmp_path, old_host, COMPARE)

    assert result.returncode == 0, result.stderr
    _live_releases_intact(old_host)
    releases = old_host / "releases"
    assert (releases / ON_MAIN / "DEPLOY_FROM").read_text() == f"{ON_MAIN}\n"
    assert "own scripts" in (releases / ON_MAIN / "deploy/deploy.sh").read_text()
    for sha in (PR_HEAD, PREVIOUS):  # a branch's own scripts never run again
        assert (releases / sha / "DEPLOY_FROM").read_text() == f"{SOURCE}\n"
        assert (
            releases / sha / "deploy/deploy.sh"
        ).read_text() == f"echo scripts of main {SOURCE}\n"
        assert sorted(p.name for p in (releases / sha).iterdir()) == ["DEPLOY_FROM", "deploy"]
    # Nothing is removed: an old release stays for the clean-up, unmarked and never asked about.
    assert (releases / STRANGER / "deploy/deploy.sh").is_file()
    assert not (releases / STRANGER / "DEPLOY_FROM").exists()
    assert STRANGER not in (tmp_path / "github.calls").read_text()


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param({}, id="GitHub unreachable"),
        # A wrong REPO that names another existing repository: every commit is "not found".
        pytest.param(
            {sha: (404, "{}") for sha in (SOURCE, ON_MAIN, PR_HEAD, PREVIOUS)}, id="wrong repo"
        ),
        pytest.param({**COMPARE, ON_MAIN: (200, '{"status": "diverged"}')}, id="main rewritten"),
        pytest.param({**COMPARE, SOURCE: (200, '{"status": "ahead"}')}, id="source not on main"),
        pytest.param({**COMPARE, PREVIOUS: (403, "rate limit")}, id="403 halfway"),
        pytest.param({**COMPARE, PR_HEAD: (429, "")}, id="429"),
        pytest.param({**COMPARE, PR_HEAD: (502, "")}, id="5xx"),
        pytest.param({**COMPARE, PR_HEAD: (301, "")}, id="moved"),
        pytest.param({**COMPARE, PR_HEAD: (200, "<html>")}, id="not JSON"),
        pytest.param({**COMPARE, PR_HEAD: (200, '{"status": "odd"}')}, id="unknown status"),
        pytest.param({**COMPARE, PR_HEAD: (200, "[]")}, id="a list"),
    ],
)
def test_bootstrap_changes_nothing_unless_github_answers_plainly_for_every_live_release(
    tmp_path: Path, old_host: Path, answers: dict[str, tuple[int, str]]
) -> None:
    result = _mark(tmp_path, old_host, answers)

    assert result.returncode == 1
    assert "nothing changed, run bootstrap.sh again" in result.stderr
    _live_releases_intact(old_host)
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS, STRANGER):
        assert not (old_host / "releases" / sha / "DEPLOY_FROM").exists()
        assert "own scripts" in (old_host / "releases" / sha / "deploy/deploy.sh").read_text()


def test_bootstrap_without_prod_anchors_on_its_own_commit(tmp_path: Path, old_host: Path) -> None:
    """Review N7: a host where prod never ran, with a wrong REPO: its own commit is not found."""
    (old_host / "prod" / "current_sha").unlink()
    wrong = {sha: (404, "{}") for sha in (SOURCE, ON_MAIN, PR_HEAD, PREVIOUS)}

    result = _mark(tmp_path, old_host, wrong)

    assert result.returncode == 1
    assert f"does not place {SOURCE} on main" in result.stderr
    assert not (old_host / "releases" / PR_HEAD / "DEPLOY_FROM").exists()


def test_bootstrap_needs_its_commit_to_give_a_release_the_scripts_of_main(
    tmp_path: Path, old_host: Path
) -> None:
    result = _mark(tmp_path, old_host, COMPARE, source="")

    assert result.returncode == 1
    assert "--source-sha" in result.stderr
    assert not (old_host / "releases" / ON_MAIN / "DEPLOY_FROM").exists()


def test_bootstrap_asks_github_nothing_when_every_live_release_is_marked(
    tmp_path: Path, old_host: Path
) -> None:
    """Review D5: a bootstrap run in an incident does not depend on the GitHub API."""
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS):
        (old_host / "releases" / sha / "DEPLOY_FROM").write_text(f"{sha}\n")

    result = _mark(tmp_path, old_host, {})

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "github.calls").exists()


def test_bootstrap_changes_nothing_while_a_deploy_holds_the_releases(
    tmp_path: Path, old_host: Path
) -> None:
    """Review D4: no release changes under a deploy that is placing or starting one."""
    lock = old_host / "releases" / ".deploy.lock"
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_SH)
        result = _mark(tmp_path, old_host, COMPARE, MARK_LOCK_WAIT="1")

    assert result.returncode == 1
    assert "a deploy holds the releases" in result.stderr
    for sha in (ON_MAIN, PR_HEAD, PREVIOUS):
        assert not (old_host / "releases" / sha / "DEPLOY_FROM").exists()
        assert "own scripts" in (old_host / "releases" / sha / "deploy/deploy.sh").read_text()


def test_bootstrap_stopped_between_its_renames_gives_the_release_its_scripts_back(
    tmp_path: Path, old_host: Path
) -> None:
    """Review N6: even when GitHub then answers nothing usable."""
    release = old_host / "releases" / PR_HEAD
    (release / "deploy").rename(release / ".deploy.old")

    result = _mark(tmp_path, old_host, {})

    assert result.returncode == 1
    assert (release / "deploy" / "deploy.sh").is_file()


def test_bootstrap_changes_nothing_while_the_state_of_an_environment_is_unknown(
    tmp_path: Path, old_host: Path
) -> None:
    (old_host / "prod" / "current_sha").write_text("")

    result = _mark(tmp_path, old_host, COMPARE)

    assert result.returncode == 1
    assert "cannot be read" in result.stderr
    assert not (tmp_path / "github.calls").exists()


# --- One rule for every history reader ----------------------------------------------------------


def test_the_scripts_that_read_a_history_share_one_program_that_takes_only_digests(
    tmp_path: Path,
) -> None:
    """Review D10: a line half written on a full disk never becomes the digest of a rollback."""
    scripts = [GATE, GATE.parent / "deploy.sh", GATE.parent / "host" / "aap-backup.sh"]
    programs = {
        line
        for script in scripts
        for line in script.read_text().splitlines()
        if line.startswith("LAST_DIGEST_AWK=")
    }
    assert len(programs) == 1
    program = programs.pop().removeprefix("LAST_DIGEST_AWK='").removesuffix("'")
    history = tmp_path / "history"
    history.write_text(
        f"2026-12-01T10:00:00Z {MAIN} {DIGEST}\n"
        f"2026-12-02T10:00:00Z {MAIN}\n"  # from before the digest was recorded
        f"2026-12-03T10:00:00Z {MAIN} sha256:{'1' * 20}\n"  # cut off
        f"2026-12-04T10:00:00Z {ON_MAIN} {OTHER_DIGEST}\n"
    )
    for awk in ("mawk", "gawk", "awk"):
        if not any(Path(d, awk).exists() for d in os.environ["PATH"].split(":")):
            continue
        found = subprocess.run(
            [awk, "-v", f"sha={MAIN}", program, str(history)], capture_output=True, text=True
        )
        assert found.stdout == f"{DIGEST}\n", awk


# --- Images of an earlier name (bootstrap.sh REMOVE_IMAGES_OF) -----------------------------------

OWN_IMAGE = "ghcr.io/example/aap"
OLD_IMAGE = "ghcr.io/example/old-name"  # the repository's name before a rename


def _remove_old_images(tmp_path: Path, value: str) -> tuple[subprocess.CompletedProcess, str]:
    bootstrap = (GATE.parent / "bootstrap.sh").read_text()
    start = bootstrap.index("remove_old_images() {")
    function = bootstrap[start : bootstrap.index("\n}\n", start) + 3]
    bin_dir = tmp_path / "images-bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker.calls"
    # `docker image ls <pattern>` widens a pattern: here it lists the host's own tags as well.
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {calls}\n'
        'if [ "$1 $2" = "image ls" ]; then\n'
        f"  printf '%s\\n' {OLD_IMAGE}:{MAIN} {OWN_IMAGE}:{ON_MAIN} {OWN_IMAGE}:{PR_HEAD}\n"
        "fi\n"
    )
    (bin_dir / "docker").chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nlog() {{ echo "$*"; }}\n{function}\nremove_old_images'],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "IMAGE": OWN_IMAGE,
            "REPO": REPO,
            "REMOVE_IMAGES_OF": value,
        },
        capture_output=True,
        text=True,
    )
    return result, calls.read_text() if calls.exists() else ""


@pytest.mark.parametrize(
    "value",
    [OWN_IMAGE, "GHCR.IO/EXAMPLE/AAP", "ghcr.io/example/*", "ghcr.io/*/aap", f"{OWN_IMAGE}:x",
     f"{OLD_IMAGE}@{DIGEST}", "ghcr.io/example/[a-z]*", "postgres", "caddy",
     "ghcr.io/someone-else/vpn"],
)  # fmt: skip
def test_old_images_are_never_named_by_a_pattern_or_as_the_own_image(
    tmp_path: Path, value: str
) -> None:
    """Review N1: the tags of the own image are the releases of dev and prod."""
    result, calls = _remove_old_images(tmp_path, value)

    assert result.returncode == 1
    assert "nothing removed" in result.stderr
    assert "image rm" not in calls


def test_only_the_tags_of_the_old_image_itself_are_removed(tmp_path: Path) -> None:
    result, calls = _remove_old_images(tmp_path, OLD_IMAGE)

    assert result.returncode == 0, result.stderr
    removed = [line for line in calls.splitlines() if line.startswith("image rm")]
    assert removed == [f"image rm {OLD_IMAGE}:{MAIN}"]

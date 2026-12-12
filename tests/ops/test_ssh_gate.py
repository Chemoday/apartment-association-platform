"""The SSH gate of the CI deploy key (deploy/ssh-gate.sh, docs/DEPLOYMENT.md "Pipeline").

What runs on the project's host comes from main: the head of a pull request brings only its image
and runs with deploy/ of the newest commit of main. The gate runs against a temporary /opt/aap,
a stub curl that answers for GitHub, and release archives whose deploy.sh only says who it is.
"""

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


def test_a_pull_request_head_gets_the_scripts_of_the_newest_main_each_time(gate: dict) -> None:
    release = gate["releases"] / PR_HEAD
    (release / "deploy").mkdir(parents=True)
    (release / "deploy/deploy.sh").write_text("echo main of yesterday\n")
    (release / "DEPLOY_FROM").write_text(f"{ON_MAIN}\n")

    result = _run(gate, f"deploy dev {PR_HEAD} {DIGEST}")

    assert result.stdout.strip() == f"deploy.sh of {MAIN} runs dev {PR_HEAD}"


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


def _mark_releases(
    tmp_path: Path, root: Path, answers: dict[str, tuple[int, str]], main: int = 200
):
    """mark_releases of bootstrap.sh, run on its own; GitHub answers `answers[sha]`, and `main`
    for the newest commit of main (whether it knows the repository)."""
    source = (GATE.parent / "bootstrap.sh").read_text()
    start = source.index("github_status() {")
    function = source[start : source.index("\n}\n", source.index("mark_releases() {")) + 3]
    bin_dir = tmp_path / "bootstrap-bin"
    bin_dir.mkdir()
    cases = "".join(
        f"  *{sha}) printf '%s' {shlex.quote(body)} > \"$out\"; echo {code} ;;\n"
        for sha, (code, body) in answers.items()
    )
    (bin_dir / "curl").write_text(
        "#!/bin/sh\nout='' url=''\n"
        'while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift 2 ;; -w|-H|--retry) shift 2 ;; '
        "-*) shift ;; *) url=$1; shift ;; esac; done\n"
        f'case "$url" in\n  */commits/main) echo "{{}}" > "$out"; echo {main} ;;\n'
        f"{cases}  *) echo 000; exit 7 ;;\nesac\n"
    )
    (bin_dir / "chown").write_text("#!/bin/sh\nexit 0\n")
    for tool in ("curl", "chown"):
        (bin_dir / tool).chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nlog() {{ echo "$*"; }}\n{function}\nmark_releases'],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "AAP_ROOT": str(root),
            "REPO": REPO,
        },
        capture_output=True,
        text=True,
    )


def test_bootstrap_marks_old_releases_of_main_and_removes_those_of_pull_requests(
    tmp_path: Path,
) -> None:
    """Review F4: a rollback or a backup never runs a branch's own deploy/ placed before."""
    root = tmp_path / "aap"
    gone = "e" * 40
    for sha in (ON_MAIN, PR_HEAD, gone, MAIN):
        (root / "releases" / sha / "deploy").mkdir(parents=True)
    (root / "releases" / MAIN / "DEPLOY_FROM").write_text(f"{MAIN}\n")  # placed by the new gate

    result = _mark_releases(
        tmp_path,
        root,
        {
            ON_MAIN: (200, '{"status": "behind"}'),
            PR_HEAD: (200, '{"status": "diverged"}'),
            gone: (404, '{"message": "Not Found"}'),
        },
    )

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in (root / "releases").iterdir()) == [MAIN, ON_MAIN]
    assert (root / "releases" / ON_MAIN / "DEPLOY_FROM").read_text() == f"{ON_MAIN}\n"


@pytest.mark.parametrize(
    ("main", "answers"),
    [
        (200, {PR_HEAD: (200, '{"status": "diverged"}'), ON_MAIN: (502, "")}),
        (200, {ON_MAIN: (200, '{"status": "behind"}'), PR_HEAD: (502, "")}),
        # A wrong REPO, or a private repository: every commit would be "not found".
        (404, {ON_MAIN: (404, ""), PR_HEAD: (404, "")}),
    ],
)
def test_bootstrap_changes_nothing_unless_github_answers_for_every_release(
    tmp_path: Path, main: int, answers: dict[str, tuple[int, str]]
) -> None:
    """Review R1, R2: a failed answer for any directory, in any order, removes none."""
    root = tmp_path / "aap"
    for sha in (ON_MAIN, PR_HEAD):
        (root / "releases" / sha / "deploy").mkdir(parents=True)

    result = _mark_releases(tmp_path, root, answers, main=main)

    assert result.returncode == 1
    assert "nothing changed, run bootstrap.sh again" in result.stderr
    for sha in (ON_MAIN, PR_HEAD):
        assert (root / "releases" / sha / "deploy").is_dir()
        assert not (root / "releases" / sha / "DEPLOY_FROM").exists()

"""install.sh --restore (docs/CONTRACT.md section 7): a fresh server takes over an association from
a backup. Its functions are sourced against a temporary AAP_ROOT, with the release's backup
script and docker stubbed; the real restore runs on the test VPS (docs/DEPLOYMENT.md)."""

import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from tests.ops.release_files import DIGEST
from tests.ops.test_install import SAFE_ENV, SCRIPT, bash

REF = "d" * 40
RUN = "run-20261207T060000Z"
PASSWORD = "restic-password-of-the-export"
BACKUP_ENV = f"RESTIC_REPOSITORY=/root/export\nRESTIC_PASSWORD={PASSWORD}\n"

# The release's aap-backup: records its arguments and settings, answers as the test says.
BACKUP_STUB = r"""#!/usr/bin/env bash
printf '%s|%s|%s|%s\n' "$*" "$AAP_BACKUP_ENV" "${AAP_BACKUP_RELEASE:-}" "$AAP_CONF" >> "$CALLS"
case $2 in
  inspect) [[ "${INSPECT_EXIT:-0}" == 0 ]] || exit "$INSPECT_EXIT"
    echo '{"schema": "backup-inspect/1", "run": "run-20261207T060000Z",
      "migrations_head": "044", "country": "LV"}' | tr -d '\n'; echo ;;
  restore) exit "${RESTORE_EXIT:-0}" ;;
esac
"""
DOCKER_STUB = 'echo "docker $*" >> "$CALLS"\nexit "${KNOWS_EXIT:-0}"\n'


@pytest.fixture
def server(tmp_path: Path) -> dict:
    root = tmp_path / "aap"
    host = root / "releases" / REF / "deploy" / "host"
    host.mkdir(parents=True)
    (host / "aap-backup.sh").write_text(BACKUP_STUB)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/usr/bin/env bash\n" + DOCKER_STUB)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    backup_env = tmp_path / "handed-over.env"
    backup_env.write_text(BACKUP_ENV)
    calls = tmp_path / "calls"
    env = {"PATH": f"{bin_dir}:{SAFE_ENV['PATH']}", "CALLS": str(calls)}
    return {"root": root, "calls": calls, "backup_env": backup_env, "env": env}


def _restore_bash(server: dict, body: str, **env: str) -> subprocess.CompletedProcess[str]:
    setup = (
        f"A_RESTORE=true A_BACKUP_ENV={shlex.quote(str(server['backup_env']))} REF={REF} "
        'VERSION=v0.4.0 RUN_KIND=restore; mkdir -p "$AAP_ROOT"'
    )
    return bash(server["root"], f"{setup}; {body}", **{**server["env"], **env})


def _calls(server: dict) -> list[str]:
    return server["calls"].read_text().splitlines() if server["calls"].exists() else []


# --- Options -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["--restore"],  # no backup
        ["--restore", "--backup-env", "/x", "--mode", "demo"],
        ["--restore", "--backup-env", "/x", "--chairman-email", "a@example.ee"],
        ["--restore", "--backup-env", "/x", "--building-address", "Näidise 1"],
        ["--restore", "--backup-env", "/x", "--invite-chairman"],
        ["--restore", "--backup-env", "-"],  # standard input without --yes
        ["--restore", "--backup-env", "/x", "--backup-run", "latest"],
        ["--restore", "--backup-env", "/x", "--backup-from", "Bad/Name"],
        ["--backup-env", "/x"],  # without --restore
        ["--backup-run", RUN],
    ],
)
def test_restore_options_stop_before_anything_happens(tmp_path: Path, args: list[str]) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={**SAFE_ENV, "AAP_ROOT": str(tmp_path / "aap")},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2, result.stderr
    assert not (tmp_path / "aap").exists()


def test_help_lists_the_restore_options() -> None:
    result = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True)

    for option in ("--restore", "--backup-env", "--backup-run", "--backup-from"):
        assert option in result.stdout


# --- Before anything is installed -----------------------------------------------------------------


def test_a_restore_needs_a_fresh_server(server: dict) -> None:
    site = server["root"] / "site"
    site.mkdir(parents=True)
    (site / "settings.env").write_text("SITE_HOST=old.example.ee\n")

    result = _restore_bash(server, "prepare_restore")

    assert result.returncode == 6
    assert "already has an installation" in result.stderr


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_the_backup_settings_stay_private_and_leave_with_the_run(server: dict, source: str) -> None:
    body = (
        'stage_backup_env; stat -c "%a" "$WORK_DIR" "$BACKUP_ENV_FILE"; cat "$BACKUP_ENV_FILE"; '
        'echo "work=$WORK_DIR"'
    )
    if source == "stdin":
        result = subprocess.run(
            ["bash", "-c", f"set -euo pipefail; source {shlex.quote(str(SCRIPT))}; "
             f"A_BACKUP_ENV=- REF={REF}; {body}"],
            env={**SAFE_ENV, **server["env"], "AAP_ROOT": str(server["root"])},
            input=BACKUP_ENV, capture_output=True, text=True,
        )  # fmt: skip
    else:
        result = _restore_bash(server, body)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:2] == ["700", "600"]
    assert "\n".join(lines[2:4]) + "\n" == BACKUP_ENV
    work = Path(lines[-1].removeprefix("work="))
    assert not work.exists()  # removed when the run ends


def test_backup_settings_without_a_repository_or_password_are_refused(server: dict) -> None:
    server["backup_env"].write_text("RESTIC_REPOSITORY=/root/export\n")

    result = _restore_bash(server, "stage_backup_env")

    assert result.returncode == 3


@pytest.mark.parametrize(
    ("inspect_exit", "knows_exit", "expected"),
    [
        ("0", "0", 0),
        ("5", "0", 3),  # unreachable, or a wrong password
        ("6", "0", 4),  # no complete run
        ("0", "3", 5),  # the release does not know the backup's migration
        ("1", "0", 1),
    ],
)
def test_the_backup_is_inspected_before_anything_is_installed(
    server: dict, inspect_exit: str, knows_exit: str, expected: int
) -> None:
    result = _restore_bash(
        server,
        f'IMAGE=ghcr.io/example/aap; IMAGE_PINNED=ghcr.io/example/aap@{DIGEST}; '
        'A_BACKUP_FROM=t0001; stage_backup_env; inspect_backup; '
        'echo "$BACKUP_RUN $BACKUP_HEAD $BACKUP_COUNTRY"',
        INSPECT_EXIT=inspect_exit, KNOWS_EXIT=knows_exit,
    )  # fmt: skip

    assert result.returncode == expected, result.stdout + result.stderr
    calls = _calls(server)
    inspect = calls[0].split("|")
    assert inspect[0] == "site inspect --from t0001"
    assert inspect[2] == REF  # the database image of the release being installed
    assert PASSWORD not in "\n".join(calls)  # the settings go by file, never as an argument
    if expected == 0:
        assert result.stdout.split()[-3:] == [RUN, "044", "LV"]
        # The release's image by its digest, never by a tag.
        assert f"ghcr.io/example/aap@{DIGEST} -m src.app.backup knows-revision 044" in calls[1]
    if expected == 5:
        assert "older than the backup" in result.stderr


def test_a_named_run_is_inspected(server: dict) -> None:
    result = _restore_bash(server, f"IMAGE=x; A_BACKUP_RUN={RUN}; stage_backup_env; inspect_backup")

    assert result.returncode == 0, result.stderr
    assert _calls(server)[0].split("|")[0] == f"site inspect {RUN}"


# --- After the empty installation runs ------------------------------------------------------------


@pytest.mark.parametrize(("restore_exit", "expected"), [("0", 0), ("5", 3), ("6", 4), ("1", 1)])
def test_the_restore_takes_the_run_and_only_the_applications_secrets(
    server: dict, restore_exit: str, expected: int
) -> None:
    result = _restore_bash(
        server,
        f"stage_backup_env; BACKUP_RUN={RUN}; restore_backup",
        RESTORE_EXIT=restore_exit,
    )

    assert result.returncode == expected, result.stdout + result.stderr
    [call] = _calls(server)
    arguments, backup_env, _, conf = call.split("|")
    assert arguments == f"site restore --app-secrets-only {RUN}"
    assert backup_env.endswith("/backup.env") and not backup_env.startswith(str(server["root"]))
    assert conf == f"{server['root']}/aap.conf"
    log = (server["root"] / "install.log").read_text()
    assert PASSWORD not in log
    if expected == 0:
        assert f"restore ok run={RUN}" in log


@pytest.mark.parametrize(
    ("option", "previous", "backup", "expected"),
    [("", "", "lv", "LV"), ("fi", "", "LV", "FI"), ("", "EE", "LV", "EE"), ("", "", "", "EE")],
)
def test_the_country_comes_from_the_option_the_install_or_the_backup(
    tmp_path: Path, option: str, previous: str, backup: str, expected: str
) -> None:
    result = bash(
        tmp_path,
        f"A_COUNTRY={option} P_COUNTRY={previous} BACKUP_COUNTRY={backup}; default_country",
    )

    assert result.stdout.strip() == expected


def test_backup_settings_written_on_another_system_lose_their_cr(server: dict) -> None:
    server["backup_env"].write_text(BACKUP_ENV.replace("\n", "\r\n"))

    result = _restore_bash(server, 'stage_backup_env; cat "$BACKUP_ENV_FILE"')

    assert result.returncode == 0, result.stderr
    assert result.stdout == BACKUP_ENV


def test_a_release_older_than_restore_is_too_old(server: dict) -> None:
    """Its aap-backup has no inspect: usage (2)."""
    result = _restore_bash(server, "IMAGE=x; stage_backup_env; inspect_backup", INSPECT_EXIT="2")

    assert result.returncode == 5
    assert "predates --restore" in result.stderr


def test_the_restore_log_stays_next_to_the_install_log(server: dict) -> None:
    result = _restore_bash(
        server, f"stage_backup_env; BACKUP_RUN={RUN}; restore_backup", RESTORE_EXIT="1"
    )

    assert result.returncode == 1
    log = server["root"] / "restore.log"
    assert log.exists() and stat.S_IMODE(log.stat().st_mode) == 0o600
    assert str(log) in result.stderr

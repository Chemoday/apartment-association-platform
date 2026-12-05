"""deploy/host/aap-backup.sh (epic E13 R6, docs/DEPLOYMENT.md "Backups") against a stub docker in a
temporary /opt/aap: the order of the steps, the refusals, what a restore keeps. Nothing on this
machine is touched; a real run is checked on dev against the storage."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SCRIPT = DEPLOY / "host" / "aap-backup.sh"
SHA = "a" * 40
IMAGE = "ghcr.io/example/aap"
DB_PASSWORD = "db-password-of-this-target"
OLD_ID = "old-installation-1"
RUN = "run-20261205T060000Z"
SAFETY = "run-20261205T090000Z"
CUT_OFF = "run-29991231T000000Z"  # still young: kept by prune
OLD_CUT_OFF = "run-20200101T000000Z"  # older than a day: forgotten by prune
SNAPSHOTS = [
    {"short_id": "d1", "tags": ["db", RUN]},
    {"short_id": "f1", "tags": ["files", RUN]},
    {"short_id": "c1", "tags": ["config", RUN]},
    # The safety run of a restore: complete, but never chosen unless named.
    {"short_id": "ds", "tags": ["pre-restore-db", SAFETY]},
    {"short_id": "fs", "tags": ["pre-restore-files", SAFETY]},
    {"short_id": "cs", "tags": ["pre-restore-config", SAFETY]},
    # Runs whose dump was cut off: no config snapshot, never chosen.
    {"short_id": "d2", "tags": ["db", CUT_OFF]},
    {"short_id": "d0", "tags": ["db", OLD_CUT_OFF]},
    {"short_id": "f0", "tags": ["files", OLD_CUT_OFF]},
]

STUB = r"""
echo "$*" >> "$CALLS"
mount_of() {  # the host side of "-v <host>:<path>" for the container path in $WANT
    local previous="" argument
    for argument in "$@"; do
        if [[ "$previous" == -v && "$argument" == *":$WANT" ]]; then echo "${argument%%:*}"; fi
        previous=$argument
    done
}
case "$*" in
  *"{{.State.Running}}"*) echo "${DB_RUNNING:-true}" ;;
  "container inspect "*) exit 0 ;;
  "stop "*) exit "${STOP_EXIT:-0}" ;;
  *"src.app.backup dump-options"*)
    [[ -z "${FAIL_OPTIONS:-}" ]] || exit 1; echo "--exclude-table-data=chat_messages" ;;
  *"src.app.backup check"*) exit "${CHECK_EXIT:-0}" ;;
  *" pg_dump "*) [[ -z "${FAIL_DUMP:-}" ]] || exit 1; echo dump ;;
  *"psql -qtAh db"*) [[ -z "${FAIL_PSQL:-}" ]] || exit 1; echo "${USERS:-0}" ;;
  *"cat config"*) exit "${CAT_CONFIG_EXIT:-0}" ;;
  *"snapshots --json"*) cat "$SNAPSHOT_FILE" ;;
  *" restore f1 "* | *" restore fs "*)
    target=$(WANT=/src/files mount_of "$@"); echo "$OLD_ID" > "$target/INSTANCE" ;;
  *" restore c1 "* | *" restore cs "*)
    target=$(WANT=/restore mount_of "$@"); mkdir -p "$target/src"
    printf 'POSTGRES_PASSWORD=old\nJWT_SECRET_KEY=old-secret\nAUTH_HASH_SECRET=old-hash\n' \
      > "$target/src/.env" ;;
esac
cat > /dev/null 2>&1 || true
"""


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def host(tmp_path: Path) -> dict:
    root = tmp_path / "aap"
    env_dir = root / "dev"
    (env_dir / "files" / "blobs").mkdir(parents=True)
    (env_dir / "current_sha").write_text(SHA + "\n")
    (env_dir / ".env").write_text(
        f"POSTGRES_PASSWORD={DB_PASSWORD}\nJWT_SECRET_KEY=new\nHEALTH_TOKEN=only-on-this-target\n"
    )
    (env_dir / "settings.env").write_text("INSTANCE_ID=new-installation-2\nPUBLIC_IP=203.0.113.9\n")
    (env_dir / "backup.env").write_text(
        "RESTIC_REPOSITORY=s3:https://storage.example/bucket/dev\nRESTIC_PASSWORD=x\n"
        "BACKUP_PING_URL=https://ping.example/abc\n"
    )
    release = root / "releases" / SHA / "deploy"
    release.mkdir(parents=True)
    (release / "docker-compose.deploy.yml").write_text(
        (DEPLOY / "docker-compose.deploy.yml").read_text()
    )
    deploys = tmp_path / "deploys"
    (release / "deploy.sh").write_text(f'echo "$*" >> {deploys}\n')
    conf = tmp_path / "aap.conf"
    conf.write_text(f"AAP_ROOT={root}\nIMAGE={IMAGE}\n")
    snapshots = tmp_path / "snapshots.json"
    snapshots.write_text(json.dumps(SNAPSHOTS))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker.calls"
    _stub(bin_dir, "docker", STUB)
    pings = tmp_path / "pings"
    # The ping URL comes on stdin (curl -K -), never as an argument.
    _stub(bin_dir, "curl", f'echo "args:$*" >> {pings}; cat >> {pings}\n')
    _stub(bin_dir, "logger", "exit 0\n")
    _stub(bin_dir, "id", "exit 1\n")  # no deploy user: the restore deploys as root
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "AAP_CONF": str(conf),
        "CALLS": str(calls),
        "SNAPSHOT_FILE": str(snapshots),
        "OLD_ID": OLD_ID,
        "BACKUP_LOCK_WAIT": "1",
    }
    return {"env_dir": env_dir, "calls": calls, "pings": pings, "deploys": deploys, "env": env}


def _run(host: dict, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), "dev", *args],
        env={**host["env"], **env},
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )


def _calls(host: dict) -> list[str]:
    return host["calls"].read_text().splitlines() if host["calls"].exists() else []


def _pings(host: dict) -> str:
    return host["pings"].read_text() if host["pings"].exists() else ""


def test_without_backup_env_backups_are_off(host: dict) -> None:
    (host["env_dir"] / "backup.env").unlink()

    result = _run(host, "backup")

    assert result.returncode == 1
    assert "backups are off" in result.stdout
    assert _calls(host) == []


def test_a_backup_takes_the_database_the_files_and_the_secrets_of_one_run(host: dict) -> None:
    result = _run(host, "backup")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(host)
    dump = next(i for i, c in enumerate(calls) if " pg_dump " in f" {c} " and "-Z0" in c)
    assert "--exclude-table-data=chat_messages" in calls[dump]
    assert "postgres:16-alpine@sha256:" in calls[dump]  # the database image of the release
    assert "--cpus 1 --memory 1g" in calls[dump]  # bounded like the app
    database = next(i for i, c in enumerate(calls) if "--stdin-filename db.dump" in c)
    files = next(i for i, c in enumerate(calls) if "--tag files" in c)
    config = next(i for i, c in enumerate(calls) if "--tag config" in c)
    assert database < files < config  # the config last: it marks the run complete
    tags = {re.search(r"--tag (run-\S+)", calls[i]).group(1) for i in (database, files, config)}
    assert len(tags) == 1
    assert "/src/files/blobs" in calls[files] and "/src/settings.env" in calls[config]
    assert not any(DB_PASSWORD in call for call in calls)  # passed by name only
    assert list((host["env_dir"] / "backups").glob("db-*.dump"))
    pings = _pings(host)
    assert 'url = "https://ping.example/abc"' in pings
    assert "ping.example" not in pings.split("url =")[0]  # not on curl's command line


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"FAIL_DUMP": "1"}, "the database backup failed"),
        ({"FAIL_OPTIONS": "1"}, "did not say what the dump leaves out"),
        ({"DB_RUNNING": "false"}, "is not running"),
    ],
)
def test_a_failing_step_fails_the_run_and_pings_the_failure(
    host: dict, env: dict, says: str
) -> None:
    result = _run(host, "backup", **env)

    assert result.returncode == 1
    assert says in result.stdout
    assert 'url = "https://ping.example/abc/fail"' in _pings(host)
    if "FAIL_OPTIONS" in env:  # never a dump without the options: the chat would stay
        assert not any(" pg_dump " in f" {call} " for call in _calls(host))


def test_a_restore_never_replaces_data_unasked(host: dict) -> None:
    result = _run(host, "restore", USERS="3")

    assert result.returncode == 4
    assert "--replace-data" in result.stdout
    calls = "\n".join(_calls(host))
    assert "DROP SCHEMA" not in calls and "stop aap-dev-backend-1" not in calls


def test_a_restore_refuses_when_it_cannot_tell_whether_the_target_is_empty(host: dict) -> None:
    result = _run(host, "restore", FAIL_PSQL="1")

    assert result.returncode == 1
    assert "nothing was changed" in result.stdout
    assert "DROP SCHEMA" not in "\n".join(_calls(host))


def test_a_restore_stops_when_the_backend_does_not_stop(host: dict) -> None:
    result = _run(host, "restore", STOP_EXIT="1")

    assert result.returncode == 1
    assert "DROP SCHEMA" not in "\n".join(_calls(host))


def test_a_restore_with_replace_data_keeps_a_safety_snapshot_first(host: dict) -> None:
    result = _run(host, "restore", "--replace-data", USERS="3")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(host)
    safety = [i for i, c in enumerate(calls) if "--tag pre-restore-" in c]
    assert len(safety) == 3  # the database, the files and the config of the target
    drop = next(i for i, c in enumerate(calls) if "DROP SCHEMA public CASCADE" in c)
    assert max(safety) < drop


def test_a_restore_takes_the_newest_complete_run_and_merges_what_it_brings(host: dict) -> None:
    (host["env_dir"] / "files" / "blobs" / "ab").mkdir()  # files of the fresh target: replaced

    result = _run(host, "restore", "--replace-data")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = "\n".join(_calls(host))
    assert "dump d1 /db.dump" in calls and "d2" not in calls  # never the cut-off run
    assert f"-v {host['env_dir']}/files:/src/files" in calls  # straight into the files directory
    secrets = (host["env_dir"] / ".env").read_text()
    assert "JWT_SECRET_KEY=old-secret" in secrets and "AUTH_HASH_SECRET=old-hash" in secrets
    assert f"POSTGRES_PASSWORD={DB_PASSWORD}" in secrets  # the database of this target
    assert "POSTGRES_PASSWORD=old" not in secrets
    assert "HEALTH_TOKEN=only-on-this-target" in secrets  # a key the backup lacked stays
    assert stat.S_IMODE((host["env_dir"] / ".env").stat().st_mode) == 0o600
    settings = (host["env_dir"] / "settings.env").read_text()
    assert f"INSTANCE_ID={OLD_ID}" in settings  # from the restored files marker
    assert "PUBLIC_IP=203.0.113.9" in settings  # this server's address stays
    assert not list(host["env_dir"].glob(".restore.*"))  # the scratch with secrets is gone
    assert host["deploys"].read_text().split() == ["dev", SHA, "--no-rollback"]


def test_a_fresh_installation_without_accounts_is_an_empty_target(host: dict) -> None:
    result = _run(host, "restore")  # no users, no files: no flag needed

    assert result.returncode == 0, result.stdout + result.stderr
    assert "pre-restore" not in "\n".join(_calls(host))


def test_a_safety_run_is_restored_when_it_is_named(host: dict) -> None:
    result = _run(host, "restore", "--replace-data", SAFETY, USERS="3")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = "\n".join(_calls(host))
    assert "dump ds /db.dump" in calls and " restore fs " in calls and " restore cs " in calls


def test_a_restore_may_read_the_snapshots_of_another_environment(host: dict) -> None:
    result = _run(host, "restore", "--from", "prod")

    assert result.returncode == 0, result.stdout + result.stderr
    assert any("snapshots --json --host aap-prod" in c for c in _calls(host))
    assert _run(host, "restore", "--from", "Bad Name").returncode == 2


def test_a_named_run_must_be_complete(host: dict) -> None:
    result = _run(host, "restore", CUT_OFF)

    assert result.returncode == 1
    assert "no complete backup run" in result.stdout


@pytest.mark.parametrize(("code", "expected"), [("0", 0), ("3", 3), ("1", 1)])
def test_verify_checks_the_newest_complete_run_and_cleans_up(
    host: dict, code: str, expected: int
) -> None:
    result = _run(host, "verify", CHECK_EXIT=code)

    assert result.returncode == expected, result.stdout + result.stderr
    calls = "\n".join(_calls(host))
    assert "dump d1 /db.dump" in calls and " ls f1" in calls
    assert "network create --internal aap-dev-verify" in calls
    assert "network rm aap-dev-verify" in calls  # cleaned up whatever happened
    ping = "abc" if expected == 0 else "abc/fail"
    assert f'url = "https://ping.example/{ping}"' in _pings(host)


def test_status_counts_complete_runs(host: dict) -> None:
    result = _run(host, "status")

    assert result.returncode == 0, result.stdout + result.stderr
    status = json.loads(result.stdout.strip().splitlines()[-1])
    assert status == {
        "schema": "backup-status/2",
        "runs": 4,
        "latest_complete": RUN,  # never the safety run
        "complete": [{"run": RUN, "safety": False}, {"run": SAFETY, "safety": True}],
    }


def test_prune_forgets_old_incomplete_runs_first_then_keeps_by_retention(host: dict) -> None:
    result = _run(host, "prune")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(host)
    stale = next(i for i, c in enumerate(calls) if c.endswith("forget d0 f0"))
    retention = next(i for i, c in enumerate(calls) if "--keep-monthly 12 --prune" in c)
    assert stale < retention
    assert not any("forget" in c and " d2" in c for c in calls)  # a young run may still finish


def test_a_run_that_fails_before_it_starts_still_pings_the_failure(host: dict) -> None:
    (host["env_dir"] / "current_sha").unlink()

    result = _run(host, "backup")

    assert result.returncode == 1
    assert "runs no release" in result.stdout
    assert 'url = "https://ping.example/abc/fail"' in _pings(host)


@pytest.mark.parametrize(("code", "expected"), [("10", "creating"), ("1", "cannot be reached")])
def test_a_missing_repository_is_created_and_an_unreachable_one_fails(
    host: dict, code: str, expected: str
) -> None:
    result = _run(host, "backup", CAT_CONFIG_EXIT=code)

    assert expected in result.stdout
    calls = "\n".join(_calls(host))
    assert (" init" in calls) == (code == "10")


def test_usage_errors(host: dict) -> None:
    assert _run(host, "backup", "extra").returncode == 2
    assert _run(host, "upload").returncode == 2
    assert subprocess.run(["bash", str(SCRIPT)], capture_output=True).returncode == 2


def test_restic_is_pinned_by_digest_and_the_units_call_the_installed_script() -> None:
    script = SCRIPT.read_text()
    assert re.search(r"^RESTIC_IMAGE=restic/restic:[\d.]+@sha256:[0-9a-f]{64}$", script, re.M)
    host_dir = DEPLOY / "host"
    units = (("aap-backup@.service", "backup"), ("aap-backup-verify@.service", "verify"))
    for unit, command in units:
        text = (host_dir / unit).read_text()
        assert f"ExecStart=/opt/aap/bin/aap-backup %i {command}" in text
        assert "ConditionPathExists=/opt/aap/%i/backup.env" in text
        assert "TimeoutStartSec=" in text
    bootstrap = (DEPLOY / "bootstrap.sh").read_text()
    assert '"$HERE/host/aap-backup.sh" "$AAP_ROOT/bin/aap-backup"' in bootstrap
    install = (DEPLOY.parent / "install" / "install.sh").read_text()
    assert '"$host/aap-backup.sh" "$AAP_ROOT/bin/aap-backup"' in install
    assert "aap-backup" in (DEPLOY / "host" / "check.sh").read_text()
    # The keys of the storage never reach the web application's environment.
    compose = yaml.safe_load((DEPLOY / "docker-compose.deploy.yml").read_text())
    environment = compose["services"]["backend"]["environment"]
    assert not {"RESTIC_PASSWORD", "RESTIC_REPOSITORY", "AWS_ACCESS_KEY_ID"} & set(environment)

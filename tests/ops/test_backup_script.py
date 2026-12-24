"""deploy/host/aap-backup.sh (epic E13 R6, docs/DEPLOYMENT.md "Backups") against a stub docker in a
temporary /opt/aap: the order of the steps, the refusals, what a restore keeps. Nothing on this
machine is touched; a real run is checked on dev against the storage."""

import json
import os
import re
import stat
import subprocess
from datetime import UTC, datetime, timedelta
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
CUT_OFF = f"{datetime.now(UTC) - timedelta(hours=1):run-%Y%m%dT%H%M%SZ}"  # young: kept by prune
OLD_CUT_OFF = "run-20200101T000000Z"  # older than a day: forgotten by prune
SNAPSHOTS = [
    {
        "short_id": "d1",
        "tags": ["db", RUN],
        "summary": {"total_files_processed": 1, "total_bytes_processed": 50000},
    },
    {
        "short_id": "f1",
        "tags": ["files", RUN],
        "summary": {"total_files_processed": 2, "total_bytes_processed": 300003},
    },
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
if [[ -n "${PGPASSWORD_SEEN:-}" && " $* " == *" pg_dump "* ]]; then
  printf '%s\n' "$PGPASSWORD" > "$PGPASSWORD_SEEN"
fi
mount_of() {  # the host side of "-v <host>:<path>" for the container path in $WANT
    local previous="" argument
    for argument in "$@"; do
        if [[ "$previous" == -v && "$argument" == *":$WANT" ]]; then echo "${argument%%:*}"; fi
        previous=$argument
    done
}
# A storage that cannot delete restic's lock files: `check` refuses while one is there.
if [[ -n "${LOCKED:-}" && "$*" == *"restic/restic:"*" check "* && "$*" != *" --no-lock "* ]]; then
  echo "unable to create lock in backend: repository is already locked" >&2
  exit 11
fi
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
  *"snapshots --json"*) [[ -z "${FAIL_SNAPSHOTS:-}" ]] || exit 1; cat "$SNAPSHOT_FILE" ;;
  *" restore f1 "* | *" restore fs "*)
    target=$(WANT=/src/files mount_of "$@"); echo "$OLD_ID" > "$target/INSTANCE" ;;
  *" restore c1 "* | *" restore cs "*)
    target=$(WANT=/restore mount_of "$@"); mkdir -p "$target/src"
    printf 'POSTGRES_PASSWORD=old\nJWT_SECRET_KEY=old-secret\nAUTH_HASH_SECRET=old-hash\n' \
      > "$target/src/.env"
    printf 'SMTP_PASSWORD=hosting-mail\nNOTIFICATIONS_HASH_SECRET=old-notif\n' \
      >> "$target/src/.env" ;;
  *" dump d1 /db.dump"*) [[ -z "${FAIL_DB_DUMP:-}" ]] || exit 1
    printf 'COPY public.alembic_version (version_num) FROM stdin;\n044\n\\.\n' ;;
  *" dump c1 /src/settings.env"*) printf 'SITE_HOST=old.example\nCOUNTRY=LV\n' ;;
  *" pg_restore -f - "*) cat ;;
  *"stats --json --mode restore-size"*) echo '{"total_size": 100}' ;;
  *"RESTIC_PASSWORD_FILE"*"--tag files"*) [[ -z "${FAIL_EXPORT_FILES:-}" ]] || exit 1 ;;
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
    (release / "deploy.sh").write_text(
        f'echo "$* digest=${{AAP_IMAGE_DIGEST:-}} as=$(cat {tmp_path}/as 2> /dev/null)"'
        f" >> {deploys}\n"
    )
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
    # Never the cut-off run: d2 as a word, not inside an image digest of the calls.
    assert "dump d1 /db.dump" in calls and not re.search(r"\bd2\b", calls)
    assert f"-v {host['env_dir']}/files:/src/files" in calls  # straight into the files directory
    secrets = (host["env_dir"] / ".env").read_text()
    assert "JWT_SECRET_KEY=old-secret" in secrets and "AUTH_HASH_SECRET=old-hash" in secrets
    assert f"POSTGRES_PASSWORD={DB_PASSWORD}" in secrets  # the database of this target
    assert "POSTGRES_PASSWORD=old" not in secrets
    assert "HEALTH_TOKEN=only-on-this-target" in secrets  # a key the backup lacked stays
    assert "SMTP_PASSWORD=hosting-mail" in secrets  # by default every key of the backup
    assert stat.S_IMODE((host["env_dir"] / ".env").stat().st_mode) == 0o600
    settings = (host["env_dir"] / "settings.env").read_text()
    assert f"INSTANCE_ID={OLD_ID}" in settings  # from the restored files marker
    assert "PUBLIC_IP=203.0.113.9" in settings  # this server's address stays
    assert not list(host["env_dir"].glob(".restore.*"))  # the scratch with secrets is gone
    assert host["deploys"].read_text().split() == ["dev", SHA, "--no-rollback", "digest=", "as="]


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

    assert result.returncode == 6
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


def test_verify_passes_when_the_storage_key_cannot_remove_locks(host: dict) -> None:
    """Task 025: an append-only key leaves every lock, and a check with a lock would refuse."""
    result = _run(host, "verify", LOCKED="1")

    assert result.returncode == 0, result.stdout + result.stderr


# The restic commands that write; every other one only reads.
WRITING = {"init", "backup", "forget", "prune"}


@pytest.mark.parametrize(
    "command",
    [
        ["backup"], ["verify"], ["restore", "--replace-data"], ["inspect"], ["status"], ["prune"],
        ["export"],
    ],
)  # fmt: skip
def test_a_command_that_only_reads_leaves_no_lock(
    host: dict, tmp_path: Path, command: list[str]
) -> None:
    if command == ["export"]:
        paths = ["--to", str(tmp_path / "export"), "--password-file", str(tmp_path / "password")]
        command = [*command, *paths]

    result = _run(host, *command, USERS="3")

    assert result.returncode == 0, result.stdout + result.stderr
    of_this_repository = [
        call.split("restic/restic:", 1)[1].split()[1:]
        for call in _calls(host)
        if "restic/restic:" in call and "RESTIC_PASSWORD_FILE" not in call
    ]
    assert of_this_repository
    for arguments in of_this_repository:
        writes = WRITING & set(arguments[:1])
        assert (arguments[0] == "--no-lock") != bool(writes), arguments


def test_status_counts_complete_runs(host: dict) -> None:
    result = _run(host, "status")

    assert result.returncode == 0, result.stdout + result.stderr
    status = json.loads(result.stdout.strip().splitlines()[-1])
    assert status == {
        "schema": "backup-status/2",
        "runs": 4,
        "latest_complete": RUN,  # never the safety run
        "complete": [
            {
                "run": RUN,
                "safety": False,
                "db_bytes": 50000,
                "files_bytes": 300003,
                "files_count": 2,
            },
            # Snapshots without a summary (an older restic): not known.
            {
                "run": SAFETY,
                "safety": True,
                "db_bytes": None,
                "files_bytes": None,
                "files_count": None,
            },
        ],
    }


def _forgotten(host: dict) -> set[str]:
    return {
        snapshot
        for call in _calls(host)
        if " forget " in f" {call} "
        for snapshot in call.split(" forget ", 1)[1].split()
    }


@pytest.mark.parametrize("written", ["pg pass", "'pg pass'", '"pg pass"'])
def test_the_database_password_is_read_as_deploy_sh_reads_it(
    host: dict, tmp_path: Path, written: str
) -> None:
    """Audit M-6: a quoted value in .env is the same password for the deploy and the backups."""
    (host["env_dir"] / ".env").write_text(f"POSTGRES_PASSWORD={written}\nJWT_SECRET_KEY=new\n")
    seen = tmp_path / "pgpassword.seen"

    result = _run(host, "backup", PGPASSWORD_SEEN=str(seen))

    assert result.returncode == 0, result.stdout + result.stderr
    assert seen.read_text() == "pg pass\n"


def test_the_backup_runs_the_release_image_by_the_digest_the_environment_ran(host: dict) -> None:
    """Review F6: never the commit tag, which a missing local image would pull from the registry;
    the environment's own history before IMAGE_DIGEST, the newest deploy of the commit anywhere."""
    digest = "sha256:" + "7" * 64
    (host["env_dir"] / "history").write_text(f"2026-12-01T10:00:00Z {SHA} {digest}\n")
    (host["env_dir"].parent / "releases" / SHA / "IMAGE_DIGEST").write_text("sha256:" + "5" * 64)

    result = _run(host, "backup")

    assert result.returncode == 0, result.stdout + result.stderr
    dump_options = next(c for c in _calls(host) if "src.app.backup dump-options" in c)
    assert f"@{digest} -m src.app.backup dump-options" in dump_options


@pytest.mark.parametrize("deploy_user", [False, True])
def test_a_restore_starts_the_image_the_environment_ran(
    host: dict, tmp_path: Path, deploy_user: bool
) -> None:
    """The restore's deploy gets the same digest as its backup tools (review R3)."""
    digest = "sha256:" + "7" * 64
    (host["env_dir"] / "history").write_text(f"2026-12-01T10:00:00Z {SHA} {digest}\n")
    if deploy_user:
        bin_dir = Path(host["env"]["PATH"].split(":", 1)[0])
        _stub(bin_dir, "id", "exit 0\n")
        # runuser -u deploy -- <command>: runs it, and says as whom.
        _stub(bin_dir, "runuser", f'echo "$2" > {tmp_path}/as; shift 3; exec "$@"\n')

    result = _run(host, "restore")

    assert result.returncode == 0, result.stdout + result.stderr
    who = "as=deploy" if deploy_user else "as="
    assert host["deploys"].read_text().split() == [
        "dev",
        SHA,
        "--no-rollback",
        f"digest={digest}",
        who,
    ]


def test_prune_forgets_old_incomplete_runs_then_prunes(host: dict) -> None:
    result = _run(host, "prune")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(host)
    forget = next(i for i, c in enumerate(calls) if " forget " in f" {c} ")
    prune = next(i for i, c in enumerate(calls) if c.endswith(" prune"))
    assert forget < prune
    assert _forgotten(host) == {"d0", "f0"}  # the young cut-off run d2 may still finish


def _runs(*names: str) -> list[dict]:
    return [
        {"short_id": f"{kind[0]}-{name}", "tags": [kind, name]}
        for name in names
        for kind in ("db", "files", "config")
    ]


def test_prune_keeps_whole_runs_across_a_week_and_a_month_edge(host: dict) -> None:
    """Audit M-6: a run's three snapshots are kept or forgotten together, by the run's time."""
    # A run taken at the very end of Sunday 2026-11-29 (UTC): its files and config snapshots are
    # written after midnight, in the next week, which restic's own --keep-weekly would count apart.
    edge = "run-20261129T235958Z"
    snapshots = _runs(
        "run-20261123T001700Z",  # week 48, older than the edge run
        edge,  # the newest run of week 48
        "run-20261130T001700Z",  # week 49; the newest run of November
        "run-20261201T001700Z",  # week 49, neither the newest of its week nor of its month
        "run-20261205T001700Z",  # the newest of week 49
        "run-20261208T061700Z",  # the newest run (week 50), and of December
    )
    Path(host["env"]["SNAPSHOT_FILE"]).write_text(json.dumps(snapshots))

    result = _run(host, "prune")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _forgotten(host) == {
        f"{kind}-{run}"
        for kind in "dfc"
        for run in ("run-20261123T001700Z", "run-20261201T001700Z")
    }


def test_prune_keeps_four_weeks_and_twelve_months(host: dict) -> None:
    weekly = [f"run-2026{month:02d}{day:02d}T001700Z" for month in range(1, 13) for day in (1, 15)]
    Path(host["env"]["SNAPSHOT_FILE"]).write_text(json.dumps(_runs(*weekly)))

    assert _run(host, "prune").returncode == 0
    forgotten = {name.split("-", 1)[1] for name in _forgotten(host)}
    kept = set(weekly) - forgotten
    # The newest of each month (the 15th), and of the last 4 weeks that have a run, which here
    # are the 15th and the 1st of December and November's 15th and 1st.
    assert kept == {f"run-2026{m:02d}15T001700Z" for m in range(1, 13)} | {
        "run-20261201T001700Z",
        "run-20261101T001700Z",
    }
    assert all(len([n for n in _forgotten(host) if n.endswith(run)]) in (0, 3) for run in weekly)


MISDATED = [
    "run-20990115T000000Z",
    "run-20261399T000000Z",
    "run-x",
    "run-2026129T000000Z",  # one digit short: a date for strptime, but last in the order of text
]


@pytest.mark.parametrize("wrong", MISDATED)
@pytest.mark.parametrize("complete", [True, False])
def test_prune_forgets_nothing_while_a_run_is_misdated(
    host: dict, wrong: str, complete: bool
) -> None:
    """Task 026: the retention counts from the newest run, so a wrong date would make every other
    run look old."""
    snapshots = _runs("run-20261101T000000Z", "run-20261201T000000Z", wrong)
    if not complete:
        snapshots.pop()
    Path(host["env"]["SNAPSHOT_FILE"]).write_text(json.dumps(snapshots))

    result = _run(host, "prune")

    assert result.returncode == 1
    assert f"dated in the future or not at all: '{wrong}'" in result.stdout
    assert not _forgotten(host)
    assert not any(call.endswith(" prune") for call in _calls(host))


@pytest.mark.parametrize("wrong", MISDATED)
def test_a_misdated_run_is_taken_only_when_it_is_named(
    host: dict, tmp_path: Path, wrong: str
) -> None:
    Path(host["env"]["SNAPSHOT_FILE"]).write_text(json.dumps([*SNAPSHOTS, *_runs(wrong)]))

    status = json.loads(_run(host, "status").stdout)
    assert status["latest_complete"] == RUN
    assert wrong in [entry["run"] for entry in status["complete"]]
    verified = _run(host, "verify")
    assert verified.returncode == 0, verified.stdout + verified.stderr
    assert "dump d1 /db.dump" in "\n".join(_calls(host))
    assert f"dated in the future or not at all: '{wrong}'" in verified.stderr
    # On a server whose clock is slow these are the newest real runs: never an older one silently.
    export = ("export", "--to", str(tmp_path / "export"), "--password-file", str(tmp_path / "key"))
    for command in (("restore",), ("inspect",), export):
        refused = _run(host, *command)
        assert refused.returncode == 1, command
        assert "name the run to take" in refused.stdout + refused.stderr
        assert f"the newest with a sound date: {RUN}" in refused.stderr
    assert "DROP SCHEMA" not in "\n".join(_calls(host))
    assert json.loads(_run(host, "inspect", wrong).stdout)["run"] == wrong
    assert json.loads(_run(host, "inspect", RUN).stdout)["run"] == RUN


def test_prune_allows_for_a_clock_that_is_a_little_ahead(host: dict) -> None:
    ahead = f"{datetime.now(UTC) + timedelta(minutes=10):run-%Y%m%dT%H%M%SZ}"
    Path(host["env"]["SNAPSHOT_FILE"]).write_text(json.dumps(_runs(ahead)))

    assert _run(host, "prune").returncode == 0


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


def test_a_restore_for_another_owner_takes_only_the_applications_secrets(host: dict) -> None:
    """install.sh --restore (task 016 of the operator): the keys the data depends on, nothing of
    the server it came from."""
    result = _run(host, "restore", "--app-secrets-only")

    assert result.returncode == 0, result.stdout + result.stderr
    secrets = (host["env_dir"] / ".env").read_text()
    assert "JWT_SECRET_KEY=old-secret" in secrets and "AUTH_HASH_SECRET=old-hash" in secrets
    assert "NOTIFICATIONS_HASH_SECRET=old-notif" in secrets
    assert "SMTP_PASSWORD" not in secrets  # the hosting's mail login stays behind
    assert f"POSTGRES_PASSWORD={DB_PASSWORD}" in secrets
    assert "HEALTH_TOKEN=only-on-this-target" in secrets


@pytest.mark.parametrize("command", ["restore", "verify", "inspect"])
def test_an_unreadable_repository_and_a_missing_run_have_their_own_codes(
    host: dict, command: str
) -> None:
    assert _run(host, command, FAIL_SNAPSHOTS="1").returncode == 5
    Path(host["env"]["SNAPSHOT_FILE"]).write_text("[]")
    assert _run(host, command).returncode == 6


def test_inspect_names_the_run_its_migration_and_country_without_an_environment(
    host: dict, tmp_path: Path
) -> None:
    """install.sh --restore asks before anything is installed: no current_sha, no .env."""
    other = tmp_path / "handed-over.env"
    other.write_text(
        "RESTIC_REPOSITORY=s3:https://storage.example/bucket/t0001\nRESTIC_PASSWORD=y\n"
    )
    (host["env_dir"] / "current_sha").unlink()
    (host["env_dir"] / ".env").unlink()

    result = _run(host, "inspect", AAP_BACKUP_ENV=str(other), AAP_BACKUP_RELEASE=SHA)

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "schema": "backup-inspect/1", "run": RUN, "migrations_head": "044", "country": "LV",
    }  # fmt: skip
    calls = "\n".join(_calls(host))
    assert f"--env-file {other}" in calls  # the file named, not the environment's backup.env
    assert "postgres:16-alpine@sha256:" in calls  # pg_restore of the named release


def _export(host: dict, target: Path, password: Path, *extra: str, **env: str):
    return _run(host, "export", "--to", str(target), "--password-file", str(password), *extra,
                **env)  # fmt: skip


def test_an_export_leaves_an_existing_parent_as_it_was(host: dict, tmp_path: Path) -> None:
    parent = tmp_path / "shared"
    parent.mkdir(mode=0o1777)
    parent.chmod(0o1777)

    result = _export(host, parent / "export", tmp_path / "password")

    assert result.returncode == 0, result.stdout + result.stderr
    assert stat.S_IMODE(parent.stat().st_mode) == 0o1777  # /tmp keeps its sticky bit


@pytest.mark.parametrize(
    ("target", "password"),
    [
        ("export", "export/password"),  # the password would travel with the folder
        ("export/", "export/password"),  # also when spelled with a slash
        ("x/../export", "export/password"),
        ("exp'ort", "password"),  # a quote in a path
        ("export dir", "password"),
        ("export", "pass*word"),
    ],
)
def test_an_export_refuses_unsafe_paths(
    host: dict, tmp_path: Path, target: str, password: str
) -> None:
    result = _export(host, tmp_path / target, tmp_path / password)

    assert result.returncode == 2
    assert not (tmp_path / target).exists()


@pytest.mark.parametrize("existing", [False, True])
def test_a_failed_export_removes_what_it_made(host: dict, tmp_path: Path, existing: bool) -> None:
    target = tmp_path / "out" / "export"
    if existing:
        target.mkdir(parents=True)  # an empty folder the caller made: emptied, kept
    password = tmp_path / "password"

    result = _export(host, target, password, FAIL_EXPORT_FILES="1")

    assert result.returncode == 1
    assert "the files could not be exported" in result.stdout
    assert not password.exists()
    assert target.exists() == existing
    if existing:
        assert list(target.iterdir()) == []
    assert not list((tmp_path / "out").glob(".aap-export.*"))  # the scratch is gone


def test_an_export_never_follows_a_link_to_another_folder(host: dict, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept").write_text("x")
    (tmp_path / "export").symlink_to(elsewhere)

    result = _export(host, tmp_path / "export", tmp_path / "password")

    assert result.returncode == 7
    assert [p.name for p in elsewhere.iterdir()] == ["kept"]


def test_a_failed_export_removes_the_parent_it_made(host: dict, tmp_path: Path) -> None:
    result = _export(host, tmp_path / "made" / "export", tmp_path / "pw", FAIL_EXPORT_FILES="1")

    assert result.returncode == 1
    assert not (tmp_path / "made").exists()


def test_inspect_keeps_its_standard_output_for_json(host: dict, tmp_path: Path) -> None:
    result = _run(host, "inspect", AAP_BACKUP_ENV=str(tmp_path / "missing.env"))

    assert result.returncode == 1
    assert result.stdout == ""
    assert "backups are off" in result.stderr


@pytest.mark.parametrize("prefix", ["", "local:"])
def test_a_repository_in_a_folder_is_mounted_for_restic(
    host: dict, tmp_path: Path, prefix: str
) -> None:
    folder = tmp_path / "export"
    folder.mkdir()
    handed_over = tmp_path / "handed-over.env"
    handed_over.write_text(f"RESTIC_REPOSITORY={prefix}{folder}\r\nRESTIC_PASSWORD=y\n")

    result = _run(host, "inspect", AAP_BACKUP_ENV=str(handed_over))

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"-v {folder}:{folder} " in "\n".join(_calls(host))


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

"""`aap-backup <env> export` and `inspect` with the real restic and PostgreSQL images (task 016 of
the operator, docs/CONTRACT.md section 6): a clean copy of one run for an association that leaves
the hosting. Needs Docker; skipped without it. Everything lives in a temporary folder."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SCRIPT = DEPLOY / "host" / "aap-backup.sh"
RESTIC = re.search(r"^RESTIC_IMAGE=(\S+)$", SCRIPT.read_text(), re.M).group(1)
POSTGRES = re.search(
    r"^\s*image:\s*(postgres:\S+)$", (DEPLOY / "docker-compose.deploy.yml").read_text(), re.M
).group(1)
RUN = "run-20261207T100000Z"
SHA = "c" * 40


def _docker_works() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not _docker_works(), reason="needs a running docker daemon")


def _docker(*args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, check=True, timeout=300
    ).stdout


def _restic(repo: Path, password: str, *args: str, mounts: tuple[str, ...] = (), stdin=None):
    volumes = [arg for mount in mounts for arg in ("-v", mount)]
    return _docker(
        "run", "--rm", "-i", "--hostname", "aap-t0001", "-e", "RESTIC_REPOSITORY=/repo",
        "-e", f"RESTIC_PASSWORD={password}", "-v", f"{repo}:/repo", *volumes, RESTIC, *args,
        stdin=stdin,
    )  # fmt: skip


@pytest.fixture(scope="module")
def tenant(tmp_path_factory: pytest.TempPathFactory):
    """A hosted tenant t0001 with one complete run in its repository, as aap-backup makes it. Its
    dump is several MB, far above a pipe's buffer, as a real one (pg_restore reads only the start
    of it for the migration head)."""
    base = tmp_path_factory.mktemp("export")
    yield _tenant(base)
    # The containers wrote as root: remove it all as root too.
    subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "sh", "-v", f"{base}:/base", RESTIC,
         "-c", "rm -rf /base/* /base/.[!.]*"],
        capture_output=True,
    )  # fmt: skip


def _tenant(base: Path) -> dict:
    root = base / "aap"
    env_dir = root / "t0001"
    (env_dir / "files" / "blobs" / "ab").mkdir(parents=True)
    (env_dir / "files" / "blobs" / "ab" / "photo").write_bytes(b"x" * 1000)
    (env_dir / "files" / "INSTANCE").write_text("hosted-installation-1\n")
    (env_dir / "current_sha").write_text(SHA + "\n")
    (env_dir / ".env").write_text(
        "POSTGRES_PASSWORD=db-of-the-hosting\nJWT_SECRET_KEY=jwt\nAUTH_HASH_SECRET=hash\n"
        "NOTIFICATIONS_HASH_SECRET=notif\nHEALTH_TOKEN=health-of-the-hosting\n"
        "SMTP_PASSWORD=mail-login-of-the-hosting\n"
    )
    (env_dir / "settings.env").write_text("SITE_HOST=t0001.hosting.example\nCOUNTRY=EE\n")
    repo = base / "repo"
    repo.mkdir()
    (env_dir / "backup.env").write_text(f"RESTIC_REPOSITORY={repo}\nRESTIC_PASSWORD=hosting\n")
    release = root / "releases" / SHA / "deploy"
    release.mkdir(parents=True)
    (release / "docker-compose.deploy.yml").write_text(
        (DEPLOY / "docker-compose.deploy.yml").read_text()
    )
    conf = base / "aap.conf"
    conf.write_text(f"AAP_ROOT={root}\nIMAGE=ghcr.io/example/aap\n")

    _restic(repo, "hosting", "init")
    name = f"aap-export-test-{os.getpid()}"
    _docker("run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=x", "-e", "POSTGRES_USER=app",
            "-e", "POSTGRES_DB=app", POSTGRES)  # fmt: skip
    try:
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "app"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            subprocess.run(["sleep", "1"], check=True)
        _docker("exec", name, "psql", "-qU", "app", "-d", "app", "-c",
                "CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY);"
                "INSERT INTO alembic_version VALUES ('044');"
                "CREATE TABLE zz_rows (body text);"
                "INSERT INTO zz_rows SELECT md5(i::text) || repeat('x', 2000) "
                "FROM generate_series(1, 2500) AS i;")  # fmt: skip
        dump = _docker("exec", name, "pg_dump", "-U", "app", "-d", "app", "-Fc", "-Z0")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    src = f"{env_dir}:/src:ro"
    _restic(repo, "hosting", "backup", "--stdin", "--stdin-filename", "db.dump", "--tag", "db",
            "--tag", RUN, "--quiet", stdin=dump)  # fmt: skip
    _restic(repo, "hosting", "backup", "/src/files/blobs", "/src/files/INSTANCE", "--tag", "files",
            "--tag", RUN, "--quiet", mounts=(src,))  # fmt: skip
    _restic(repo, "hosting", "backup", "/src/.env", "/src/settings.env", "--tag", "config",
            "--tag", RUN, "--quiet", mounts=(src,))  # fmt: skip
    assert len(dump) > 1_000_000  # several pipe buffers
    return {"base": base, "root": root, "env_dir": env_dir, "conf": conf}


def _backup(tenant: dict, env: str, *args: str, **extra: str) -> subprocess.CompletedProcess:
    # No deploy user here, also on a host that has one: the restore deploys as the test's user.
    bin_dir = tenant["base"] / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "id").write_text("#!/usr/bin/env bash\nexit 1\n")
    (bin_dir / "id").chmod(0o755)
    return subprocess.run(
        ["bash", str(SCRIPT), env, *args],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "AAP_CONF": str(tenant["conf"]),
            **extra,
        },  # fmt: skip
        capture_output=True,
        text=True,
        timeout=600,
    )


@pytest.fixture(scope="module")
def exported(tenant: dict) -> dict:
    target = tenant["env_dir"] / "export" / RUN
    password_file = tenant["base"] / "export-password"
    result = _backup(tenant, "t0001", "export", "--to", str(target), "--password-file",
                     str(password_file), "--json")  # fmt: skip
    return {"result": result, "target": target, "password_file": password_file}


def test_an_export_carries_the_data_and_only_the_applications_secrets(
    tenant: dict, exported: dict
) -> None:
    result, target, password_file = (
        exported["result"],
        exported["target"],
        exported["password_file"],
    )

    assert result.returncode == 0, result.stderr
    [line] = result.stdout.splitlines()  # logs go to standard error
    report = json.loads(line)
    assert report["schema"] == "backup-export/1"
    assert (report["run"], report["repository"]) == (RUN, str(target))
    assert set(report["snapshots"]) == {"db", "files", "config"}
    assert report["carried"] == {
        "env": ["JWT_SECRET_KEY", "AUTH_HASH_SECRET", "NOTIFICATIONS_HASH_SECRET"],
        "settings": ["COUNTRY"],
    }
    assert report["migrations_head"] == "044"
    assert report["sizes"]["files_bytes"] >= 1000
    password = password_file.read_text()
    assert stat.S_IMODE(password_file.stat().st_mode) == 0o600
    assert password not in result.stdout + result.stderr  # never printed
    assert [p.name for p in (tenant["env_dir"] / "export").iterdir()] == [RUN]  # no scratch left

    snapshots = json.loads(_restic(target, password, "snapshots", "--json"))
    assert {snap["hostname"] for snap in snapshots} == {"aap-site"}  # what install.sh restores
    config = next(snap["short_id"] for snap in snapshots if "config" in snap["tags"])
    env = _restic(target, password, "dump", config, "/src/.env").decode()
    assert [line.split("=")[0] for line in env.splitlines()] == [
        "JWT_SECRET_KEY", "AUTH_HASH_SECRET", "NOTIFICATIONS_HASH_SECRET",
    ]  # fmt: skip
    assert "hosting" not in env  # no password, token or mail login of the hosting
    modes = {
        entry["path"]: entry["mode"] & 0o777
        for entry in map(json.loads, _restic(target, password, "ls", "--json", config).splitlines())
        if entry.get("struct_type") == "node"
    }
    assert modes["/src/.env"] == 0o600  # the secrets stay private in the export too
    settings = _restic(target, password, "dump", config, "/src/settings.env").decode()
    assert settings == "COUNTRY=EE\n"
    files = next(snap["short_id"] for snap in snapshots if "files" in snap["tags"])
    listing = _restic(target, password, "ls", files).decode()
    assert "/src/files/INSTANCE" in listing and "/src/files/blobs/ab/photo" in listing

    # The association's server reads the export as a site of its own, before it installs.
    handed_over = tenant["base"] / "handed-over.env"
    handed_over.write_text(f"RESTIC_REPOSITORY={target}\nRESTIC_PASSWORD={password}\n")
    inspected = _backup(tenant, "site", "inspect", AAP_BACKUP_ENV=str(handed_over),
                        AAP_BACKUP_RELEASE=SHA)  # fmt: skip
    assert inspected.returncode == 0, inspected.stderr
    assert json.loads(inspected.stdout) == {
        "schema": "backup-inspect/1", "run": RUN, "migrations_head": "044", "country": "EE",
    }  # fmt: skip


def test_an_export_never_overwrites_and_leaves_nothing_when_it_fails(tenant: dict) -> None:
    occupied = tenant["base"] / "occupied"
    occupied.mkdir()
    (occupied / "something").write_text("x")
    password_file = tenant["base"] / "unused-password"

    result = _backup(tenant, "t0001", "export", "--to", str(occupied), "--password-file",
                     str(password_file))  # fmt: skip
    assert result.returncode == 7
    assert not password_file.exists()

    taken = tenant["base"] / "taken-password"
    taken.write_text("keep me")
    result = _backup(tenant, "t0001", "export", "--to", str(tenant["base"] / "new"),
                     "--password-file", str(taken))  # fmt: skip
    assert result.returncode == 7
    assert taken.read_text() == "keep me"

    missing = tenant["base"] / "no-such-run"
    result = _backup(tenant, "t0001", "export", "--to", str(missing), "--password-file",
                     str(tenant["base"] / "p3"), "run-20200101T000000Z")  # fmt: skip
    assert result.returncode == 6
    assert not missing.exists() and not (tenant["base"] / "p3").exists()


def test_the_export_restores_into_a_fresh_installation_as_the_same_association(
    tenant: dict, exported: dict
) -> None:
    """What install.sh --restore runs once the empty installation is up: the data, the files and
    the installation id come back; of the secrets only the application's."""
    assert exported["result"].returncode == 0, exported["result"].stderr
    password = exported["password_file"].read_text()
    name = f"rt{os.getpid()}"
    root = tenant["root"]
    env_dir = root / name
    (env_dir / "files" / "blobs").mkdir(parents=True)
    (env_dir / "current_sha").write_text(SHA + "\n")
    deploys = tenant["base"] / "deploys"
    (root / "releases" / SHA / "deploy" / "deploy.sh").write_text(f'echo "$*" >> {deploys}\n')
    (env_dir / ".env").write_text(
        "POSTGRES_PASSWORD=target-db\nJWT_SECRET_KEY=fresh\nAUTH_HASH_SECRET=fresh\n"
        "NOTIFICATIONS_HASH_SECRET=fresh\nHEALTH_TOKEN=target-health\n"
    )
    (env_dir / "settings.env").write_text(
        "SITE_HOST=own.example.ee\nINSTANCE_ID=fresh-installation\nCOUNTRY=EE\n"
    )
    handed_over = tenant["base"] / "restore.env"
    handed_over.write_text(f"RESTIC_REPOSITORY={exported['target']}\nRESTIC_PASSWORD={password}\n")
    network, db = f"aap-{name}_private", f"aap-{name}-db-1"
    _docker("network", "create", network)
    try:
        _docker("run", "-d", "--name", db, "--network", network, "--network-alias", "db",
                "-e", "POSTGRES_PASSWORD=target-db", "-e", "POSTGRES_USER=app",
                "-e", "POSTGRES_DB=app", POSTGRES)  # fmt: skip
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", db, "pg_isready", "-h", "127.0.0.1", "-U", "app"],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            subprocess.run(["sleep", "1"], check=True)

        result = _backup(tenant, name, "restore", "--app-secrets-only", "--from", "site",
                         AAP_BACKUP_ENV=str(handed_over))  # fmt: skip

        assert result.returncode == 0, result.stdout + result.stderr
        query = "SELECT (SELECT version_num FROM alembic_version), (SELECT count(*) FROM zz_rows)"
        restored = _docker("exec", db, "psql", "-tAU", "app", "-d", "app", "-c", query)
        assert restored.decode().strip() == "044|2500"
    finally:
        subprocess.run(["docker", "rm", "-f", db], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)

    assert (env_dir / "files" / "INSTANCE").read_text().strip() == "hosted-installation-1"
    assert (env_dir / "files" / "blobs" / "ab" / "photo").read_bytes() == b"x" * 1000
    settings = (env_dir / "settings.env").read_text()
    assert "INSTANCE_ID=hosted-installation-1" in settings  # the same installation
    assert "SITE_HOST=own.example.ee" in settings  # with this server's name
    secrets = dict(line.split("=", 1) for line in (env_dir / ".env").read_text().splitlines())
    assert (secrets["JWT_SECRET_KEY"], secrets["AUTH_HASH_SECRET"]) == ("jwt", "hash")
    assert secrets["NOTIFICATIONS_HASH_SECRET"] == "notif"
    assert secrets["POSTGRES_PASSWORD"] == "target-db"
    assert secrets["HEALTH_TOKEN"] == "target-health"
    assert "SMTP_PASSWORD" not in secrets
    assert deploys.read_text().split() == [name, SHA, "--no-rollback"]

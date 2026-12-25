"""Deployment configuration (deploy/): limits, log rotation, edge body limits, host scripts.

The scripts run on the VPS as root or as the deploy user; here they run against stub commands
(docker, du, df, logger) in a temporary /opt/aap, so nothing on this machine is touched.
"""

import fcntl
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SHA_DEV = "a" * 40
SHA_DEV_PREVIOUS = "b" * 40
SHA_PROD = "c" * 40
SHA_OLD = "d" * 40
SHA_OLDER = "e" * 40
IMAGE = "ghcr.io/example/aap"
DIGEST = "sha256:" + "9" * 64  # the image every test release was placed with
# The secrets an environment's .env must hold (epic E17 H7), test-only values.
SECRETS_ENV = (
    "POSTGRES_PASSWORD=pg-secret\nJWT_SECRET_KEY=jwt-secret\nAUTH_HASH_SECRET=hash-secret\n"
    "SMTP_PASSWORD='smtp pass with spaces'\n"
)


def _compose(name: str) -> dict:
    return yaml.safe_load((DEPLOY / name).read_text())


CADDY_IMAGE = _compose("edge/docker-compose.yml")["services"]["caddy"]["image"]


@pytest.mark.parametrize("compose_file", ["docker-compose.deploy.yml", "edge/docker-compose.yml"])
def test_every_service_rotates_its_logs_and_has_a_memory_limit(compose_file: str) -> None:
    for name, service in _compose(compose_file)["services"].items():
        logging = service.get("logging", {})
        assert logging.get("driver") == "json-file", name
        assert logging["options"]["max-size"] == "10m", name
        assert logging["options"]["max-file"] == "3", name
        assert service.get("mem_limit"), name
        assert service.get("pids_limit"), name


def test_backend_runs_read_only_with_a_small_tmpfs() -> None:
    backend = _compose("docker-compose.deploy.yml")["services"]["backend"]

    assert backend["read_only"] is True
    assert backend["tmpfs"] == ["/tmp:size=64m"]
    assert backend["mem_limit"] == "512m"
    assert backend["cpus"] == 2


def test_backend_keeps_uploaded_files_in_the_host_directory_of_its_environment() -> None:
    backend = _compose("docker-compose.deploy.yml")["services"]["backend"]

    [mount] = backend["volumes"]
    assert mount["type"] == "bind"
    assert mount["source"] == "${AAP_ROOT:-/opt/aap}/${APP_ENV}/files"
    assert mount["target"] == backend["environment"]["FILES_DIR"] == "/data/files"
    # A missing directory must fail the deploy, not become an empty root-owned one.
    assert mount["bind"]["create_host_path"] is False


def _settings(env_name: str) -> dict[str, str]:
    lines = (DEPLOY / "environments" / f"{env_name}.env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def test_without_its_settings_an_environment_is_a_real_installation() -> None:
    """Epic E13 R1: demo mode, the seed and uploads in demo only where the settings say so."""
    environment = _compose("docker-compose.deploy.yml")["services"]["backend"]["environment"]

    assert environment["DEMO_MODE_ENABLED"] == "${DEMO_MODE_ENABLED:-false}"
    assert environment["SEED_DEMO_DATA"] == "${SEED_DEMO_DATA:-false}"
    assert environment["FILES_IN_DEMO"] == "${FILES_IN_DEMO:-false}"
    assert environment["ENABLED_PLUGINS"] == "${ENABLED_PLUGINS:-common.csv_export}"
    assert environment["INSTANCE_ID"].startswith("${INSTANCE_ID:?")


def test_dev_and_prod_are_the_public_demo_with_their_own_installation_ids() -> None:
    dev, prod = _settings("dev"), _settings("prod")

    assert (
        sorted(dev)
        == sorted(prod)
        == [
            "DEMO_MODE_ENABLED",
            "ENABLED_PLUGINS",
            "FILES_IN_DEMO",
            "INSTANCE_ID",
            "SEED_DEMO_DATA",
        ]
    )
    for settings in (dev, prod):
        assert settings["DEMO_MODE_ENABLED"] == settings["SEED_DEMO_DATA"] == "true"
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", settings["INSTANCE_ID"])
    assert (dev["INSTANCE_ID"], prod["INSTANCE_ID"]) == ("project-dev", "project-prod")
    # Uploads in demo mode on dev only (epic E11).
    assert (dev["FILES_IN_DEMO"], prod["FILES_IN_DEMO"]) == ("true", "false")
    # Epic E12: countries.ee.building_registry on dev, epic E15: the AI provider on dev (its
    # account in /opt/aap/dev/.env); prod keeps the default plugins.
    assert dev["ENABLED_PLUGINS"] == (
        "common.csv_export,countries.ee.building_registry,common.ai_google"
    )
    assert prod["ENABLED_PLUGINS"] == "common.csv_export"


def test_database_caps_its_write_ahead_log_and_temp_files() -> None:
    db = _compose("docker-compose.deploy.yml")["services"]["db"]

    assert "max_wal_size=256MB" in db["command"]
    assert "temp_file_limit=512MB" in db["command"]
    assert db["mem_limit"] == "384m"


INSTALL = DEPLOY.parent / "install"


def test_edge_limits_request_bodies_and_raises_them_only_on_upload_routes() -> None:
    site_rules = (DEPLOY / "edge" / "site.caddy").read_text()
    caddyfile = (DEPLOY / "edge" / "Caddyfile").read_text()
    site = (INSTALL / "Caddyfile").read_text()

    assert re.findall(r"max_size (\S+)", site_rules) == ["4MB", "20MB", "8MB", "2MB", "1MB"]
    assert "path_regexp ^/api/v1/issues/[^/]+/photos$" in site_rules
    assert "path_regexp ^/api/v1/setup/(csv|check|apply)$" in site_rules
    # Every environment of both kinds of server goes through the same limits and timeouts.
    for edge in (caddyfile, site):
        assert "max_size" not in edge
        assert (
            _timeouts(edge)
            == _timeouts(caddyfile)
            == ["read_header 10s", "read_body 3m", "idle 2m"]
        )
    imports = r"^\s*import (\S+site\.caddy) (\S+)$"
    assert re.findall(imports, caddyfile, re.M) == [
        ("/etc/caddy/site.caddy", "aap-prod-backend"),
        ("/etc/caddy/site.caddy", "aap-dev-backend"),
    ]
    assert re.findall(imports, site, re.M) == [("/etc/caddy/site.caddy", "aap-site-backend")]


def test_every_route_of_the_edge_bounds_its_wait_for_the_backend() -> None:
    """A stuck backend frees the edge's connections (audit DOS-04)."""
    site_rules = (DEPLOY / "edge" / "site.caddy").read_text()
    proxies = re.findall(r"reverse_proxy \{args\[0\]\}:8000(.*?)\n\t\}", site_rules, re.S)

    assert len(proxies) == site_rules.count("reverse_proxy") == 5
    for proxy in proxies:
        assert "dial_timeout 5s" in proxy and "response_header_timeout 2m" in proxy


def _timeouts(caddyfile: str) -> list[str]:
    block = caddyfile.split("timeouts {", 1)[1].split("}", 1)[0]
    return [line.strip() for line in block.splitlines() if line.strip()]


@pytest.mark.parametrize("script", sorted(p.name for p in DEPLOY.rglob("*.sh")))
def test_shell_scripts_parse(script: str) -> None:
    (path,) = list(DEPLOY.rglob(script))
    subprocess.run(["bash", "-n", str(path)], check=True)


def test_host_and_environment_files_hold_no_secrets() -> None:
    files = [*(DEPLOY / "hosts").glob("*.env"), *(DEPLOY / "environments").glob("*.env")]
    assert len(files) >= 3
    for host_file in files:
        for line in host_file.read_text().splitlines():
            if line.startswith("#") or "=" not in line:
                continue
            key = line.split("=", 1)[0]
            assert not re.search(r"PASSWORD|SECRET|TOKEN|KEY", key), f"{host_file.name}: {key}"


# --- stubs -------------------------------------------------------------------------------------


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def host(tmp_path: Path) -> dict:
    """A temporary /opt/aap with two environments and a stub docker that logs its calls."""
    root = tmp_path / "aap"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for env_name, current, previous in (
        ("dev", SHA_DEV, SHA_DEV_PREVIOUS),
        ("prod", SHA_PROD, None),
    ):
        (root / env_name).mkdir(parents=True)
        (root / env_name / "current_sha").write_text(current + "\n")
        if previous:
            (root / env_name / "previous_sha").write_text(previous + "\n")
    releases = root / "releases"
    three_hours_ago = time.time() - 3 * 3600
    for sha in (SHA_DEV, SHA_DEV_PREVIOUS, SHA_PROD, SHA_OLD, SHA_OLDER):
        (releases / sha / "deploy").mkdir(parents=True)
        os.utime(releases / sha, (three_hours_ago, three_hours_ago))
    conf = tmp_path / "aap.conf"
    conf.write_text(f"AAP_ROOT={root}\nIMAGE={IMAGE}\nDISK_BUDGET_GB=1\n")
    calls = tmp_path / "docker.calls"
    # Networks that exist, one per line, as "<name> <attached container>...": every network a test
    # may ask about exists unless the test empties this file; the edge proxy is attached to none.
    networks = tmp_path / "docker.networks"
    networks.write_text("aap-edge-dev\naap-edge-prod\n")
    tags = "\n".join([SHA_DEV, SHA_DEV_PREVIOUS, SHA_PROD, SHA_OLD, SHA_OLDER, "main", "<none>"])
    _stub(
        bin_dir,
        "docker",
        f'echo "$*" >> {calls}\n'
        'if [[ "$1 $2" == "image ls" && "$*" == *"{{.Tag}}"* ]]; then\n'
        f"  printf '%s\\n' {' '.join(repr(t) for t in tags.split())}\n"
        "fi\n"
        'if [[ "$1" == ps ]]; then [[ -z "${FAIL_PS:-}" ]] || exit 1;'
        ' printf "%s\\n" "${PS_CONFIG_FILES:-}"; exit 0; fi\n'
        'if [[ "$1 $2" == "network inspect" ]]; then\n'
        f'  line=$(grep -m1 "^$3\\( \\|$\\)" {networks}) || exit 1\n'
        '  [[ "$*" == *--format* ]] && echo "${line#* }"\n'
        "  exit 0\n"
        "fi\n"
        f'[[ "$1 $2" == "network create" ]] && echo "$3" >> {networks}\n'
        'if [[ "$1 $2" == "container inspect" ]]; then\n'
        '  [[ -z "${NO_EDGE_PROXY:-}" ]] || exit 1\n'
        f'  grep " $3\\( \\|$\\)" {networks} | cut -d" " -f1 | tr "\\n" " "\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$1 $2" == "network connect" ]]; then\n'
        f'  sed -i "s/^$3\\( .*\\)\\?$/& $4/" {networks}\n'
        "fi\n"
        'if [[ "$1" == compose && "$*" == *" run "* ]]; then exit "${RUN_EXIT:-0}"; fi\n'
        'if [[ "$1" == compose && "$*" == *" up "* ]]; then\n'
        f'  echo "runs $IMAGE_REF" >> {calls}\n'
        f'  echo "settings $INSTANCE_ID $DEMO_MODE_ENABLED $SEED_DEMO_DATA $FILES_IN_DEMO'
        f' $ENABLED_PLUGINS" >> {calls}\n'
        f'  [[ "$*" != *--remove-orphans* ]]'
        f' || echo "revision $AAP_SECRETS_REVISION" >> {calls}\n'
        '  [[ -z "${FAIL_UP:-}" || "$*" != *--remove-orphans* ]] || exit 1\n'
        '  [[ -z "${FAIL_DB_UP:-}" || "$*" != *" db" ]] || exit 1\n'
        "fi\n",
    )
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "AAP_CONF": str(conf)}
    return {
        "root": root,
        "releases": releases,
        "calls": calls,
        "networks": networks,
        "env": env,
        "bin": bin_dir,
    }


def _removed_images(host: dict) -> set[str]:
    if not host["calls"].exists():
        return set()
    return {
        line.split()[-1].rsplit(":", 1)[1]
        for line in host["calls"].read_text().splitlines()
        if line.startswith("image rm ")
    }


def test_cleanup_keeps_current_and_previous_releases_of_every_environment(host: dict) -> None:
    result = _cleanup(host)

    assert result.returncode == 0, result.stderr
    assert _removed_images(host) == {SHA_OLD, SHA_OLDER}
    remaining = {p.name for p in host["releases"].iterdir() if p.is_dir()}
    assert remaining == {SHA_DEV, SHA_DEV_PREVIOUS, SHA_PROD}
    # Only tags of the project's image are touched, never a host-wide prune.
    assert not any("prune" in line for line in host["calls"].read_text().splitlines())


def _cleanup(host: dict, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(DEPLOY / "cleanup.sh")],
        env={**host["env"], **env},
        capture_output=True,
        text=True,
    )


def test_cleanup_skips_while_another_deploy_holds_the_lock(host: dict) -> None:
    with open(host["releases"] / ".deploy.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)  # a deploy of the other environment is running
        result = _cleanup(host)

    assert result.returncode == 0
    assert "skipped" in result.stdout
    assert _removed_images(host) == set()
    assert (host["releases"] / SHA_OLD).exists()


def test_cleanup_keeps_a_release_that_was_just_downloaded_or_touched(host: dict) -> None:
    # ssh-gate.sh has fetched (or touched) it; its deploy has not taken the lock yet, or it is a
    # rollback to an old release whose deploy.sh takes no lock at all.
    os.utime(host["releases"] / SHA_OLD)

    result = _cleanup(host)

    assert result.returncode == 0, result.stderr
    assert _removed_images(host) == {SHA_OLDER}
    assert (host["releases"] / SHA_OLD).exists()


def test_cleanup_removes_nothing_without_a_current_release(host: dict) -> None:
    for env_name in ("dev", "prod"):
        for state in ("current_sha", "previous_sha"):
            (host["root"] / env_name / state).unlink(missing_ok=True)

    result = subprocess.run(
        ["bash", str(DEPLOY / "cleanup.sh")], env=host["env"], capture_output=True, text=True
    )

    assert result.returncode == 0
    assert _removed_images(host) == set()
    assert len([p for p in host["releases"].iterdir() if p.is_dir()]) == 5


@pytest.mark.parametrize("state", ["", "\n", "aaaa\n", "a" * 39 + "\n"])
def test_cleanup_removes_nothing_while_the_current_release_of_an_environment_is_unknown(
    host: dict, state: str
) -> None:
    """Review D8: a state file emptied by a full disk would make prod's release look unneeded."""
    (host["root"] / "prod" / "current_sha").write_text(state)

    result = _cleanup(host)

    assert result.returncode == 0
    assert "cannot be read; nothing removed" in result.stdout
    assert _removed_images(host) == set()
    assert len([p for p in host["releases"].iterdir() if p.is_dir()]) == 5


def test_cleanup_keeps_the_releases_of_an_environment_the_settings_leave_out(host: dict) -> None:
    """Review N2: a wrong ENVIRONMENTS never hides prod's releases."""
    conf = Path(host["env"]["AAP_CONF"])
    conf.write_text(conf.read_text() + "ENVIRONMENTS=dev\n")

    assert _cleanup(host).returncode == 0
    assert SHA_PROD not in _removed_images(host)
    assert (host["releases"] / SHA_PROD).is_dir()


@pytest.mark.parametrize("broken", ["current_sha missing after a deploy", "previous_sha garbage"])
def test_cleanup_removes_nothing_while_any_state_is_broken(host: dict, broken: str) -> None:
    """Review N3."""
    prod = host["root"] / "prod"
    if broken.startswith("current_sha"):
        (prod / "history").write_text(f"2026-12-01T10:00:00Z {SHA_PROD}\n")
        (prod / "current_sha").unlink()
    else:
        (prod / "previous_sha").write_text("garbage\n")

    result = _cleanup(host)

    assert "nothing removed" in result.stdout
    assert _removed_images(host) == set()


def test_cleanup_keeps_the_release_a_container_runs_from(host: dict) -> None:
    """Review N4: a deploy that could not write its state still runs; its release stays."""
    config = f"{host['releases']}/{SHA_OLD}/deploy/docker-compose.deploy.yml"

    assert _cleanup(host, PS_CONFIG_FILES=config).returncode == 0
    assert SHA_OLD not in _removed_images(host)
    assert (host["releases"] / SHA_OLD).is_dir()


def test_cleanup_keeps_a_release_just_moved_aside(host: dict) -> None:
    """Review N5: a rename keeps the old mtime; the sweep goes by ctime."""
    aside = host["releases"] / f".replaced.{SHA_DEV}.4242"
    aside.mkdir()
    os.utime(aside, (time.time() - 5 * 3600, time.time() - 5 * 3600))

    assert _cleanup(host).returncode == 0
    assert aside.is_dir()


def test_cleanup_removes_nothing_while_docker_cannot_say_which_releases_run(host: dict) -> None:
    """Review R1: an outside answer that fails never makes a release unneeded."""
    assert _cleanup(host, FAIL_PS="1").returncode == 0
    assert _removed_images(host) == set()
    assert len([p for p in host["releases"].iterdir() if p.is_dir()]) == 5


def test_cleanup_puts_back_a_release_left_only_aside(host: dict) -> None:
    """Review R3: a gate stopped between its renames, long ago; the release is prod's current."""
    aside = host["releases"] / f".replaced.{SHA_PROD}.4242"
    (host["releases"] / SHA_PROD).rename(aside)
    os.utime(aside, (time.time() - 5 * 3600, time.time() - 5 * 3600))

    assert _cleanup(host).returncode == 0
    assert (host["releases"] / SHA_PROD).is_dir()
    assert not aside.exists()


def test_a_deploy_whose_state_cannot_be_written_fails_loudly_and_cleans_nothing(
    host: dict,
) -> None:
    """Review N4: the release runs; the clean-up must not act on a stale state."""
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)
    (host["root"] / "dev" / "current_sha.new").mkdir()  # a write there fails

    result = _deploy(host, "f" * 40)

    assert result.returncode == 1
    assert "RUNS, but" in result.stdout
    assert _removed_images(host) == set()


def test_cleanup_never_follows_a_link_under_releases(host: dict, tmp_path: Path) -> None:
    """Review D6: rm of "<link>/" would empty the target, here the data of an environment."""
    target = tmp_path / "precious"
    target.mkdir()
    (target / "data").write_text("keep\n")
    (host["releases"] / ("9" * 40)).symlink_to(target)

    assert _cleanup(host).returncode == 0
    assert (target / "data").read_text() == "keep\n"
    assert (host["releases"] / ("9" * 40)).is_symlink()


def _disk_check(host: dict, used_bytes: int, free_pct: int) -> subprocess.CompletedProcess:
    _stub(host["bin"], "du", f'printf "{used_bytes}\\t%s\\n" "${{@: -1}}"\n')
    _stub(
        host["bin"],
        "df",
        f'echo "1B-blocks Avail"\necho "1000 {free_pct * 10}"\n',
    )
    _stub(host["bin"], "logger", f'echo "$*" >> {host["root"]}/logger.calls\n')
    return subprocess.run(
        ["bash", str(DEPLOY / "host" / "aap-disk-check.sh")],
        env=host["env"],
        capture_output=True,
        text=True,
    )


def test_disk_check_is_quiet_within_the_budget(host: dict) -> None:
    result = _disk_check(host, used_bytes=100 * 1024 * 1024, free_pct=50)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("ok: platform uses 100 MB = 9% of 1 GB")
    assert not (host["root"] / "logger.calls").exists()


@pytest.mark.parametrize(
    ("used_mb", "free_pct", "expected"),
    [
        (800, 50, "platform above 70% of its disk budget"),
        (900, 50, "platform above 85% of its disk budget"),
        (100, 15, "host disk below 20% free"),
    ],
)
def test_disk_check_warns_in_the_journal_and_fails(
    host: dict, used_mb: int, free_pct: int, expected: str
) -> None:
    result = _disk_check(host, used_bytes=used_mb * 1024 * 1024, free_pct=free_pct)

    assert result.returncode == 1
    assert expected in result.stdout
    logged = (host["root"] / "logger.calls").read_text()
    assert "-t aap-disk-check -p user.warning" in logged
    assert expected in logged


def _deploy(
    host: dict, sha: str, env_name: str = "dev", digest: str | None = DIGEST, **env: str
) -> subprocess.CompletedProcess:
    """deploy.sh of this checkout; the release of `sha` was placed with its image `digest`."""
    if digest is not None:
        (host["releases"] / sha).mkdir(parents=True, exist_ok=True)
        (host["releases"] / sha / "IMAGE_DIGEST").write_text(f"{digest}\n")
    return subprocess.run(
        ["bash", str(DEPLOY / "deploy.sh"), env_name, sha],
        env={**host["env"], **env},
        capture_output=True,
        text=True,
    )


def test_a_healthy_deploy_records_the_release_and_then_cleans_up(host: dict) -> None:
    new_sha = "f" * 40
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, new_sha)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (host["root"] / "dev" / "current_sha").read_text().strip() == new_sha
    assert (host["root"] / "dev" / "previous_sha").read_text().strip() == SHA_DEV
    # Kept: dev's new current and previous, prod's current; SHA_DEV_PREVIOUS is no longer needed.
    assert _removed_images(host) == {SHA_DEV_PREVIOUS, SHA_OLD, SHA_OLDER}
    # The deploy released its shared lock before the clean-up took the exclusive one.
    assert "skipped" not in result.stdout


@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_a_deploy_starts_the_environment_with_its_settings(host: dict, env_name: str) -> None:
    (host["root"] / env_name / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, env_name)

    assert result.returncode == 0, result.stdout + result.stderr
    settings = _settings(env_name)
    expected = " ".join(
        settings[key]
        for key in (
            "INSTANCE_ID",
            "DEMO_MODE_ENABLED",
            "SEED_DEMO_DATA",
            "FILES_IN_DEMO",
            "ENABLED_PLUGINS",
        )
    )
    assert f"settings {expected}" in host["calls"].read_text().splitlines()


def test_a_deploy_runs_the_image_by_its_digest_and_records_it(host: dict) -> None:
    """docs/CONTRACT.md section 1: never by its tag, which can be moved."""
    new_sha = "f" * 40
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, new_sha)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = host["calls"].read_text().splitlines()
    assert {line for line in calls if line.startswith("runs ")} == {f"runs {IMAGE}@{DIGEST}"}
    # Known by its commit too, for cleanup.sh and the backups.
    assert f"tag {IMAGE}@{DIGEST} {IMAGE}:{new_sha}" in calls
    assert not any(f"pull --quiet {IMAGE}:" in line for line in calls)
    history = (host["root"] / "dev" / "history").read_text().split()
    assert history[1:] == [new_sha, DIGEST]


@pytest.mark.parametrize("digest", [None, "", "latest", "sha256:" + "9" * 63, "sha256:" + "G" * 64])
def test_a_release_without_a_valid_image_digest_starts_nothing(
    host: dict, digest: str | None
) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, digest=digest)

    assert result.returncode == 1
    assert "no image digest" in result.stdout
    assert not host["calls"].exists()
    assert (host["root"] / "dev" / "current_sha").read_text().strip() == SHA_DEV


def test_a_failed_deploy_rolls_back_to_the_image_the_environment_ran(host: dict) -> None:
    """Review F5: IMAGE_DIGEST of a release is the newest deploy of the commit anywhere; the
    rollback runs what this environment ran, from its history."""
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)
    ran = "sha256:" + "7" * 64
    (host["root"] / "dev" / "history").write_text(
        f"2026-12-01T10:00:00Z {SHA_DEV} sha256:{'6' * 64}\n2026-12-02T10:00:00Z {SHA_DEV} {ran}\n"
    )
    previous = host["releases"] / SHA_DEV
    (previous / "IMAGE_DIGEST").write_text("sha256:" + "5" * 64 + "\n")  # a later deploy elsewhere
    rollbacks = host["root"] / "rollbacks"
    (previous / "deploy" / "deploy.sh").write_text(
        f'echo "$1 $2 $3 $AAP_IMAGE_DIGEST" >> {rollbacks}\n'
    )

    result = _deploy(host, "f" * 40, FAIL_UP="1")

    assert result.returncode == 1
    assert rollbacks.read_text().split() == ["dev", SHA_DEV, "--no-rollback", ran]


def test_a_deploy_without_settings_for_its_environment_starts_nothing(host: dict) -> None:
    result = _deploy(host, "f" * 40, "staging")

    assert result.returncode == 2
    assert "no settings for staging" in result.stdout
    assert not host["calls"].exists()


def _network_lines(host: dict) -> dict[str, list[str]]:
    return {
        line.split()[0]: line.split()[1:]
        for line in host["networks"].read_text().splitlines()
        if line.strip()
    }


def test_a_deploy_creates_its_edge_network_and_attaches_the_running_edge_proxy(host: dict) -> None:
    """The first deploy after epic E17 H1 runs before bootstrap.sh: the site must stay reachable."""
    host["networks"].write_text("")
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _network_lines(host) == {"aap-edge-dev": ["aap-edge-caddy-1"]}
    calls = host["calls"].read_text().splitlines()
    assert calls.index("network connect aap-edge-dev aap-edge-caddy-1") < next(
        i for i, call in enumerate(calls) if " up " in f" {call} "
    )


def test_a_deploy_leaves_an_attached_edge_proxy_and_an_existing_network_alone(host: dict) -> None:
    host["networks"].write_text("aap-edge-dev aap-edge-caddy-1\n")
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = host["calls"].read_text()
    assert "network create" not in calls
    assert "network connect" not in calls


def test_a_deploy_without_an_edge_proxy_only_creates_the_network(host: dict) -> None:
    """An installation whose edge proxy is not running yet (install.sh starts it later)."""
    host["networks"].write_text("")
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, NO_EDGE_PROXY="1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _network_lines(host) == {"aap-edge-dev": []}
    assert "network connect" not in host["calls"].read_text()


MIGRATE = (
    "run --rm --no-deps -T --name aap-dev-migrate --entrypoint python backend"
    " -m src.core.startup migrate"
)


def test_a_deploy_migrates_with_the_new_image_before_it_starts_the_release(host: dict) -> None:
    """Epic E17 H6: the database first, then the migration in a one-off container, then up."""
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = host["calls"].read_text().splitlines()
    database = next(
        i for i, call in enumerate(calls) if call.endswith("up -d --wait --wait-timeout 180 db")
    )
    migrate = next(i for i, call in enumerate(calls) if call.endswith(MIGRATE))
    release = next(i for i, call in enumerate(calls) if "--remove-orphans" in call)
    assert database < migrate < release


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("10", "the installation marker refused"),
        ("11", "a migration failed"),
        ("12", "the database cannot be reached"),
        ("124", "took longer than 900 s"),
        ("137", "took longer than 900 s"),
        ("3", "exit code 3"),
    ],
)
def test_a_failed_migration_stops_the_deploy_and_leaves_the_running_release(
    host: dict, code: str, says: str
) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, RUN_EXIT=code)

    assert result.returncode == 1
    assert says in result.stdout
    assert f"dev still runs {SHA_DEV}" in result.stdout
    assert "rolling back" not in result.stdout  # nothing new started, nothing to roll back
    calls = host["calls"].read_text()
    assert "--remove-orphans" not in calls
    assert (host["root"] / "dev" / "current_sha").read_text().strip() == SHA_DEV
    assert _removed_images(host) == set()


def test_a_migration_past_its_time_limit_is_ended_in_its_container_and_on_the_server(
    host: dict,
) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, RUN_EXIT="124")

    assert result.returncode == 1
    calls = host["calls"].read_text().splitlines()
    assert calls.count("rm -f aap-dev-migrate") == 2  # before the run, and after the timeout
    assert any("pg_terminate_backend" in call and "aap-migrate" in call for call in calls)


def test_a_database_that_does_not_start_stops_the_deploy(host: dict) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40, FAIL_DB_UP="1")

    assert result.returncode == 1
    assert "the database did not start" in result.stdout
    assert "src.core.startup migrate" not in host["calls"].read_text()


def test_a_failed_deploy_never_cleans_up(host: dict) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)
    result = _deploy(host, "f" * 40, FAIL_UP="1")

    assert result.returncode == 1
    assert "health check FAILED" in result.stdout
    assert _removed_images(host) == set()
    assert (host["root"] / "dev" / "current_sha").read_text().strip() == SHA_DEV


def _docker_works() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def _caddy_validate(etc_caddy: Path, *env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "docker", "run", "--rm", "-v", f"{etc_caddy}:/etc/caddy:ro",
            *[arg for pair in env for arg in ("-e", pair)], CADDY_IMAGE,
            "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )  # fmt: skip


@pytest.mark.skipif(not _docker_works(), reason="needs a running docker daemon")
def test_caddyfile_validates_with_the_pinned_caddy() -> None:
    result = _caddy_validate(
        DEPLOY / "edge",
        "HTTPS_PORT=8443",
        "PROD_HOST=prod.example.test",
        "DEV_HOST=dev.example.test",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Valid configuration" in result.stdout + result.stderr


@pytest.mark.skipif(not _docker_works(), reason="needs a running docker daemon")
@pytest.mark.parametrize("tls_mode", ["acme", "internal"])
def test_the_caddyfile_of_an_installation_validates(tmp_path: Path, tls_mode: str) -> None:
    """As install.sh lays it out: install/Caddyfile next to deploy/edge/site.caddy."""
    shutil.copy(INSTALL / "Caddyfile", tmp_path / "Caddyfile")
    shutil.copy(DEPLOY / "edge" / "site.caddy", tmp_path / "site.caddy")

    result = _caddy_validate(tmp_path, "SITE_HOST=kyhistu.example.test", f"TLS_MODE={tls_mode}")

    assert result.returncode == 0, result.stdout + result.stderr


def test_the_edge_site_of_a_release_defines_no_global_name() -> None:
    """docs/CONTRACT.md section 1, "The edge site": directives of one site only, so the files of
    two releases can be imported into one configuration (an operator updating in waves)."""
    text = (DEPLOY / "edge" / "site.caddy").read_text()
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]

    assert not [line for line in lines if re.match(r"^\(\S+\)\s*\{", line)]  # no snippet
    assert not lines[0].startswith("{")  # no global options
    assert set(re.findall(r"\{args\[([^\]]*)\]\}", text)) == {"0"}  # one argument: the alias
    # Its names inside the operator's site block are its own: every matcher starts with aap_.
    matchers = set(re.findall(r"@(\w+)", "\n".join(lines)))
    assert matchers and all(name.startswith("aap_") for name in matchers), matchers
    assert not [line for line in lines if line.strip().startswith("import ")]  # self-contained


@pytest.mark.skipif(not _docker_works(), reason="needs a running docker daemon")
def test_the_edge_sites_of_two_releases_validate_in_one_configuration(tmp_path: Path) -> None:
    """Release N and N-1 behind one Caddy (docs/CONTRACT.md section 1): each site imports the
    file of its own release. The older file here differs, as a changed limit would."""
    site = (DEPLOY / "edge" / "site.caddy").read_text()
    older = site.replace("max_size 20MB", "max_size 10MB")
    assert older != site
    for release, text in (("v0.3.0", site), ("v0.2.0", older)):
        (tmp_path / release).mkdir()
        (tmp_path / release / "site.caddy").write_text(text)
    (tmp_path / "Caddyfile").write_text(
        "{\n\tservers {\n\t\ttimeouts {\n\t\t\tread_body 3m\n\t\t}\n\t}\n}\n\n"
        "a.example.test {\n\ttls internal\n"
        "\timport /etc/caddy/v0.3.0/site.caddy aap-a-backend\n}\n\n"
        "b.example.test {\n\ttls internal\n"
        "\timport /etc/caddy/v0.2.0/site.caddy aap-b-backend\n}\n"
    )

    result = _caddy_validate(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Valid configuration" in result.stdout + result.stderr
    # Each site goes to its own backend with the limits of its own release.
    routes = _caddy_adapt(tmp_path)["apps"]["http"]["servers"]["srv0"]["routes"]
    by_host = {route["match"][0]["host"][0]: json.dumps(route) for route in routes}
    assert '"aap-a-backend:8000"' in by_host["a.example.test"]
    assert "aap-b-backend" not in by_host["a.example.test"]
    assert '"aap-b-backend:8000"' in by_host["b.example.test"]
    assert '"max_size": 20000000' in by_host["a.example.test"]
    assert '"max_size": 10000000' in by_host["b.example.test"]
    assert '"max_size": 20000000' not in by_host["b.example.test"]


def _caddy_adapt(etc_caddy: Path) -> dict:
    result = subprocess.run(
        [
            "docker", "run", "--rm", "-v", f"{etc_caddy}:/etc/caddy:ro", CADDY_IMAGE,
            "caddy", "adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# --- Health checks (issue #166) ----------------------------------------------------------------

ROOT = DEPLOY.parent


@pytest.mark.parametrize("compose_file", ["deploy/docker-compose.deploy.yml", "docker-compose.yml"])
def test_health_checks_are_rare_once_started_and_fast_while_starting(compose_file: str) -> None:
    """Every check is a new process in the container (docs/DEPLOYMENT.md "Resource limits")."""
    services = yaml.safe_load((ROOT / compose_file).read_text())["services"]
    backend = services["backend"]["healthcheck"]
    db = services["db"]["healthcheck"]

    assert backend["test"] == ["CMD", "python", "-S", "-I", "/app/src/core/healthcheck.py"]
    assert db["test"] == ["CMD", "pg_isready", "-U", "app", "-d", "app"]  # no shell in between
    # Deployed: every 2 minutes (epic E17 H4: Docker restarts nothing on unhealthy, the uptime
    # monitor reads /health/detail); locally 30 s, because an engine older than 25 ignores
    # start_interval and would wait a whole interval for the first check.
    deployed = compose_file.startswith("deploy/")
    interval = "2m" if deployed else "30s"
    backend_start, db_start = ("120s", "120s") if deployed else ("60s", "30s")
    for check, start_interval, start_period in (
        (backend, "2s", backend_start),
        (db, "1s", db_start),
    ):
        assert check["interval"] == interval
        assert check["start_interval"] == start_interval
        assert check["start_period"] == start_period
        assert check["retries"] == 3


def test_the_backend_check_is_in_the_image_where_compose_runs_it() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert (ROOT / "src/core/healthcheck.py").is_file()
    assert "WORKDIR /app" in dockerfile and "COPY src ./src" in dockerfile


def _seconds(value: str) -> int:
    assert value.endswith("s"), value
    return int(value[:-1])


def test_a_backend_ready_within_its_start_period_is_seen_healthy_before_the_wait_ends() -> None:
    """deploy.sh rolls back when `up --wait` times out. A release that never gets ready times out
    (whatever its checks say); one that is ready within the start period is checked every
    start_interval there, so it is seen healthy before the wait ends (epic E17 H4)."""
    backend = _compose("docker-compose.deploy.yml")["services"]["backend"]["healthcheck"]
    wait = int(re.search(r"--wait-timeout (\d+)", (DEPLOY / "deploy.sh").read_text()).group(1))

    seen_by = (
        _seconds(backend["start_period"])
        + _seconds(backend["start_interval"])
        + _seconds(backend["timeout"])
    )
    assert seen_by < wait


@pytest.mark.parametrize(
    ("version", "accepted"),
    [("28.1.1", True), ("25.0.0", True), ("28.1.1-ce", True), ("24.0.7", False), ("", False),
     ("rc", False)],
)  # fmt: skip
def test_bootstrap_refuses_a_docker_engine_without_start_interval(
    tmp_path: Path, version: str, accepted: bool
) -> None:
    """The version check of bootstrap.sh, run on its own under the script's shell options."""
    source = (DEPLOY / "bootstrap.sh").read_text()
    start = source.index("docker_version=$(")
    check = source[start : source.index("\n\n", start)]
    docker = tmp_path / "docker"
    docker.write_text(f"#!/usr/bin/env bash\necho {shlex.quote(version)}\n")
    docker.chmod(0o755)

    result = subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{check}\necho passed"],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )

    assert (result.stdout.strip() == "passed") is accepted, result.stderr
    if not accepted:
        assert "Docker Engine 25 or newer is needed" in result.stderr


def test_only_an_association_site_sends_hsts_without_subdomains() -> None:
    """The project's edge serves HTTPS on 8443 (443 belongs to another service): HSTS there would
    send http://<host> straight to 443 for a year."""
    hsts = r"^\s*header Strict-Transport-Security (.*)$"
    site = (INSTALL / "Caddyfile").read_text()
    assert re.findall(hsts, site, re.M) == ['"max-age=31536000"']
    for edge in ("edge/site.caddy", "edge/Caddyfile"):
        assert not re.findall(hsts, (DEPLOY / edge).read_text(), re.M), edge


def test_uvicorn_trusts_forwarded_headers_only_where_the_edge_alone_reaches_it() -> None:
    entrypoint = (DEPLOY.parent / "entrypoint.sh").read_text()
    assert '--forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"' in entrypoint
    compose = _compose("docker-compose.deploy.yml")
    backend = compose["services"]["backend"]
    assert backend["environment"]["FORWARDED_ALLOW_IPS"] == "*"
    # The reasons "*" is safe here: no published port, and the only network the edge shares with
    # the backend is the environment's own edge network (epic E17 H1).
    assert "ports" not in backend
    assert set(backend["networks"]) == {"private", "edge"}
    assert compose["networks"]["edge"] == {"external": True, "name": "aap-edge-${APP_ENV}"}
    local = yaml.safe_load((DEPLOY.parent / "docker-compose.yml").read_text())["services"][
        "backend"
    ]
    assert "FORWARDED_ALLOW_IPS" not in (local.get("environment") or {})


def test_the_database_network_has_no_route_out_and_the_database_no_edge() -> None:
    compose = _compose("docker-compose.deploy.yml")
    assert compose["networks"]["private"] == {"internal": True}
    assert compose["services"]["db"]["networks"] == ["private"]


def test_the_edge_proxy_joins_one_edge_network_per_environment_of_its_host() -> None:
    """Each edge network holds the edge proxy and one backend; the old shared one stays for a
    rollback to a release from before epic E17 H1."""
    edge = _compose("edge/docker-compose.yml")
    assert "networks" not in edge and "networks" not in edge["services"]["caddy"]
    layouts = {
        "networks.project.yml": {"prod": "aap-edge-prod", "dev": "aap-edge-dev"},
        "networks.site.yml": {"site": "aap-edge-site"},
    }
    for name, own in layouts.items():
        layout = _compose(f"edge/{name}")
        expected = {**own, "legacy": "aap-edge"}
        assert set(layout["services"]["caddy"]["networks"]) == set(expected), name
        assert layout["networks"] == {
            key: {"external": True, "name": value} for key, value in expected.items()
        }, name


def test_every_script_that_starts_the_edge_creates_and_uses_its_networks() -> None:
    bootstrap = (DEPLOY / "bootstrap.sh").read_text()
    assert "for network in aap-edge-prod aap-edge-dev aap-edge; do" in bootstrap
    assert '-f "$AAP_ROOT/edge/networks.project.yml"' in bootstrap
    install = (DEPLOY.parent / "install" / "install.sh").read_text()
    assert 'for network in "aap-edge-$ENV_NAME" aap-edge; do' in install
    assert '-f "$AAP_ROOT/edge/networks.site.yml"' in install
    check = (DEPLOY / "host" / "check.sh").read_text()
    assert '"$AAP_ROOT/edge/networks.project.yml"' in check
    uninstall = (DEPLOY.parent / "install" / "uninstall.sh").read_text()
    assert "docker network rm aap-edge-site aap-edge" in uninstall


def test_containers_hold_no_rights_they_do_not_use() -> None:
    """Epic E17 H2: the backend needs no capability; the database entrypoint still needs root's
    rights to own its data directory; the edge proxy only binds ports 80 and 443."""
    deploy = _compose("docker-compose.deploy.yml")["services"]
    caddy = _compose("edge/docker-compose.yml")["services"]["caddy"]
    for service in (deploy["backend"], deploy["db"], caddy):
        assert service["security_opt"] == ["no-new-privileges:true"]
    assert deploy["backend"]["cap_drop"] == ["ALL"] and "cap_add" not in deploy["backend"]
    assert "cap_drop" not in deploy["db"] and "cap_add" not in deploy["db"]
    assert caddy["cap_drop"] == ["ALL"] and caddy["cap_add"] == ["NET_BIND_SERVICE"]


def test_third_party_images_are_pinned_by_digest_in_one_place() -> None:
    """A tag may bring another image on any pull; each image has a single pin, and the scripts
    read the edge image from the edge compose file instead of repeating it."""
    pinned = re.compile(r"^[a-z0-9./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
    db = _compose("docker-compose.deploy.yml")["services"]["db"]["image"]
    assert pinned.match(db), db
    assert pinned.match(CADDY_IMAGE), CADDY_IMAGE
    scripts = [
        DEPLOY / "bootstrap.sh",
        DEPLOY.parent / "install" / "install.sh",
        DEPLOY / "deploy.sh",
        DEPLOY / "host" / "check.sh",
    ]
    for script in scripts:
        text = script.read_text()
        assert not re.search(r"\b(caddy|postgres):\d", text), script.name
    read_pin = "sed -n 's/^ *image: *//p'"
    assert read_pin in (DEPLOY / "bootstrap.sh").read_text()
    assert read_pin in (DEPLOY.parent / "install" / "install.sh").read_text()
    edge_file = (DEPLOY / "edge" / "docker-compose.yml").read_text()
    assert re.findall(r"^ *image: *(.+)$", edge_file, re.M) == [CADDY_IMAGE]


def test_the_host_check_covers_the_directory_that_keeps_the_secrets() -> None:
    """bootstrap.sh creates it with the owner and mode that check.sh expects."""
    bootstrap = (DEPLOY / "bootstrap.sh").read_text()
    assert 'install -d -o deploy -g deploy -m 750 "$AAP_ROOT/dev" "$AAP_ROOT/prod"' in bootstrap
    check = (DEPLOY / "host" / "check.sh").read_text()
    assert (
        """stat -c '%U:%G %a' "$AAP_ROOT/$env_name" 2> /dev/null)" == "deploy:deploy 750" ]]"""
        in check
    )


SECRET_NAMES = {
    "POSTGRES_PASSWORD",
    "JWT_SECRET_KEY",
    "AUTH_HASH_SECRET",
    "NOTIFICATIONS_HASH_SECRET",
    "SMTP_PASSWORD",
    "HEALTH_TOKEN",
    "AI_GOOGLE_API_KEY",
    "AI_GOOGLE_VERTEX_CREDENTIALS_B64",
}


def test_secrets_reach_the_containers_as_files_never_as_variables() -> None:
    """Epic E17 H7: `docker inspect` shows no secret; DATABASE_URL holds no password."""
    compose = _compose("docker-compose.deploy.yml")
    backend = compose["services"]["backend"]
    db = compose["services"]["db"]
    secret_like = re.compile(r"PASSWORD|SECRET|TOKEN|API_KEY|CREDENTIALS")
    assert not [name for name in backend["environment"] if secret_like.search(name)]
    assert "@db:5432" in backend["environment"]["DATABASE_URL"]
    assert ":" not in backend["environment"]["DATABASE_URL"].split("//")[1].split("@")[0]
    assert db["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/secrets/POSTGRES_PASSWORD"
    assert "POSTGRES_PASSWORD" not in db["environment"]
    # Compose does not notice a changed secret file: deploy.sh hashes them into labels.
    assert backend["labels"]["aap.secrets-revision"] == "${AAP_SECRETS_REVISION:-none}"
    assert "labels" not in db  # its password is read only when the database is created
    assert set(compose["secrets"]) == SECRET_NAMES
    for name, secret in compose["secrets"].items():
        assert secret["file"] == "${AAP_ROOT:-/opt/aap}/${APP_ENV}/secrets/" + name
    mounted = {(item if isinstance(item, str) else item["target"]) for item in backend["secrets"]}
    assert mounted == (SECRET_NAMES - {"POSTGRES_PASSWORD"}) | {"DATABASE_PASSWORD"}


def test_a_deploy_writes_the_secret_files_from_env(host: dict) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 0, result.stdout + result.stderr
    directory = host["root"] / "dev" / "secrets"
    assert {path.name for path in directory.iterdir()} == SECRET_NAMES
    assert (directory / "POSTGRES_PASSWORD").read_text() == "pg-secret"  # no line break
    assert (directory / "SMTP_PASSWORD").read_text() == "smtp pass with spaces"  # quotes off
    assert (directory / "HEALTH_TOKEN").read_text() == ""  # optional: empty
    assert stat.S_IMODE((directory / "JWT_SECRET_KEY").stat().st_mode) == 0o444
    calls = host["calls"].read_text()
    assert "pg-secret" not in calls and "jwt-secret" not in calls  # never on a command line


@pytest.mark.parametrize("missing", ["POSTGRES_PASSWORD", "JWT_SECRET_KEY", "AUTH_HASH_SECRET"])
def test_a_deploy_without_a_required_secret_starts_nothing(host: dict, missing: str) -> None:
    env = "".join(line + "\n" for line in SECRETS_ENV.splitlines() if not line.startswith(missing))
    (host["root"] / "dev" / ".env").write_text(env)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 1
    assert f"{missing} is missing" in result.stdout
    calls = host["calls"].read_text() if host["calls"].exists() else ""
    assert " up " not in calls


def _revisions(host: dict) -> list[str]:
    return [c for c in host["calls"].read_text().splitlines() if c.startswith("revision ")]


def test_a_changed_secret_changes_the_revision_label_and_only_then(host: dict) -> None:
    env = host["root"] / "dev" / ".env"
    env.write_text(SECRETS_ENV)
    assert _deploy(host, "f" * 40).returncode == 0
    assert _deploy(host, "f" * 40).returncode == 0  # the same release again, nothing changed
    env.write_text(SECRETS_ENV.replace("smtp pass with spaces", "a new smtp password"))
    assert _deploy(host, "f" * 40).returncode == 0

    first, again, changed = (line.split() for line in _revisions(host))
    assert first == again
    assert changed[1] != first[1]  # the backend is recreated


def test_quotes_around_a_value_are_dropped_and_a_stale_temporary_file_does_not_block(
    host: dict,
) -> None:
    (host["root"] / "dev" / ".env").write_text(SECRETS_ENV + 'HEALTH_TOKEN="in double quotes"\n')
    directory = host["root"] / "dev" / "secrets"
    directory.mkdir()
    (directory / "SMTP_PASSWORD.new").write_text("left by an interrupted deploy")
    (directory / "SMTP_PASSWORD.new").chmod(0o444)

    result = _deploy(host, "f" * 40)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (directory / "HEALTH_TOKEN").read_text() == "in double quotes"
    assert (directory / "SMTP_PASSWORD").read_text() == "smtp pass with spaces"
    assert not (directory / "SMTP_PASSWORD.new").exists()


def test_the_load_test_target_writes_the_same_secrets() -> None:
    target = (DEPLOY.parent / "tests" / "load" / "target.sh").read_text()
    listed = re.search(r"for name in ([A-Z0-9_ \\\n]+); do", target).group(1)
    assert set(listed.replace("\\", " ").split()) == SECRET_NAMES


def test_the_base_images_of_the_backend_image_are_pinned_by_digest() -> None:
    """A tag can be moved to another image (audit M-8)."""
    dockerfile = (DEPLOY.parent / "Dockerfile").read_text()
    bases = re.findall(r"^FROM\s+(\S+)", dockerfile, re.M)
    assert bases and all(re.search(r"@sha256:[0-9a-f]{64}$", base) for base in bases), bases

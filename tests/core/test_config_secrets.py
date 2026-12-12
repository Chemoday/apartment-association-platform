"""Secrets from files (epic E17 H7, docs/DEPLOYMENT.md "Host configuration as code")."""

from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from src.core.config import Settings


@pytest.fixture
def secrets_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("JWT_SECRET_KEY", "AUTH_HASH_SECRET", "SMTP_PASSWORD", "DATABASE_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "JWT_SECRET_KEY").write_text("jwt-from-a-file-at-least-32-bytes-long\n")
    (tmp_path / "SMTP_PASSWORD").write_text("")
    return tmp_path


def _settings(secrets_dir: Path | None, **values: str) -> Settings:
    # Never a developer's local .env: it would win over the files.
    return Settings(
        _env_file=None, _secrets_dir=str(secrets_dir) if secrets_dir else None, **values
    )


def test_a_secret_is_read_from_its_file(secrets_dir: Path) -> None:
    settings = _settings(secrets_dir)

    assert (
        settings.JWT_SECRET_KEY.get_secret_value() == "jwt-from-a-file-at-least-32-bytes-long"
    )  # no line break
    assert settings.SMTP_PASSWORD.get_secret_value() == ""


def test_an_environment_variable_still_wins(
    secrets_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", "jwt-from-the-environment-at-least-32-b")

    assert _settings(secrets_dir).JWT_SECRET_KEY.get_secret_value().startswith("jwt-from-the-env")


def test_the_database_password_goes_into_the_url(secrets_dir: Path) -> None:
    (secrets_dir / "DATABASE_PASSWORD").write_text("p@ss/w%rd:1")

    settings = _settings(secrets_dir, DATABASE_URL="postgresql+asyncpg://app@db:5432/app")

    url = make_url(settings.DATABASE_URL)
    assert (url.username, url.password, url.host, url.database) == (
        "app",
        "p@ss/w%rd:1",
        "db",
        "app",
    )


def test_without_a_database_password_the_url_stays_as_it_is(secrets_dir: Path) -> None:
    url = "postgresql+asyncpg://app:local@localhost:5432/app"

    assert _settings(secrets_dir, DATABASE_URL=url).DATABASE_URL == url

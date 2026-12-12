"""Application settings loaded from environment variables (and an optional .env file).

On a deployed host the secrets come as files in SECRETS_DIR (/run/secrets, Compose secrets
written by deploy.sh; epic E17 H7): one file per setting, named like it. An environment variable
of the same name still wins, so local Docker and the tests need no files.
"""

import os
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# Environments where test-only switches may be on (FILES_IN_DEMO, AUTH_MAIL_IN_DEMO, sessionless
# tokens, demo data without demo mode): an allowlist, so an unknown name fails closed.
NON_PRODUCTION_ENVIRONMENTS = frozenset({"local", "dev", "test"})

SECRETS_DIR = os.environ.get("SECRETS_DIR", "/run/secrets")

# HS256 keys shorter than the hash output are brute-forceable (RFC 7518, section 3.2).
MIN_JWT_SECRET_BYTES = 32
MIN_HEALTH_TOKEN_BYTES = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        secrets_dir=SECRETS_DIR if os.path.isdir(SECRETS_DIR) else None,
    )

    APP_NAME: str = "Apartment Association Platform"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = "local"

    DATABASE_URL: str = "postgresql+asyncpg://app:app@localhost:5432/app"
    # The database password apart from the URL (a Compose secret on a deployed host, E17 H7);
    # put into DATABASE_URL when set.
    DATABASE_PASSWORD: SecretStr = SecretStr("")

    # Allows the X-Demo-User-Id header to impersonate any user. Off unless enabled explicitly:
    # docker-compose.yml, the test suite and the public demo deployment turn it on.
    DEMO_MODE_ENABLED: bool = False
    # Seed the demo building "KÜ Sõpruse 12" into an EMPTY database at startup (src/app/seed.py).
    # Off unless enabled explicitly: a real association must never get fictitious residents.
    SEED_DEMO_DATA: bool = False
    # Which installation the database and the files belong to (epic E13 R1, src/core/instance/):
    # lowercase letters, digits and "-", 3 to 64 characters. Required by the startup check in
    # entrypoint.sh; empty here only so that tools and tests importing the settings still work.
    INSTANCE_ID: str = ""

    # Required: the app refuses to start without it (src/modules/auth/policies.py,
    # validate_auth_settings). Empty here only so that tools importing the settings still work.
    JWT_SECRET_KEY: SecretStr = SecretStr("")
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_TTL_MINUTES: int = Field(default=15, ge=1)

    # Login (module auth, docs/ARCHITECTURE.md 4.7). Key of every auth hash: required, at least
    # 32 bytes; rotating it ends every session and voids every open link and invitation.
    AUTH_HASH_SECRET: SecretStr = SecretStr("")
    # The refresh cookie lives this long and is extended on use; a session ends after the cap.
    AUTH_SESSION_IDLE_DAYS: int = Field(default=7, ge=1)
    AUTH_SESSION_MAX_DAYS: int = Field(default=90, ge=1)
    # Accept access tokens without a session id (create_access_token in tests). Only allowed for
    # ENVIRONMENT local, dev or test.
    AUTH_ALLOW_SESSIONLESS_TOKENS: bool = False
    # The hourly clean-up of ended sessions, used or expired links and old attempts.
    AUTH_CLEANUP_ENABLED: bool = True
    # The invitation queue (epic E13 R4a): at most this many invitation e-mails per installation
    # in any hour (a regular mailbox limits how much it sends), and its worker loop.
    AUTH_INVITATION_MAILS_PER_HOUR: int = Field(default=30, ge=1)
    AUTH_INVITATION_QUEUE_ENABLED: bool = True
    # How long a join code on paper is valid (epic E13 R4c).
    AUTH_JOIN_CODE_DAYS: int = Field(default=30, ge=1, le=365)
    # Send login e-mails while demo mode is on (only ENVIRONMENT local, dev or test, and dev only
    # behind a password gate: in demo mode anyone can act as the chairman).
    AUTH_MAIL_IN_DEMO: bool = False
    # Optional: in demo mode, only these recipient domains (comma-separated) get login e-mails.
    AUTH_DEMO_MAIL_DOMAINS: str = ""
    # Active tenants plus pending tenant invitations allowed per apartment (owner decision).
    MAX_TENANTS_PER_APARTMENT: int = Field(default=3, ge=1)

    # Comma-separated plugin modules under src/plugins/ (docs/ARCHITECTURE.md).
    ENABLED_PLUGINS: str = "common.csv_export"

    # The built client (docs/FRONTEND_GIT_WORKFLOW.md). Served at / when it holds an index.html.
    FRONTEND_DIST_DIR: str = "frontend/dist"

    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True

    # Notifications (docs/ARCHITECTURE.md section 3): the whole module, the language of messages
    # sent outside the app when a user chose none, and the local time zone of the building
    # (reading deadlines end at local midnight).
    NOTIFICATIONS_ENABLED: bool = True
    DEFAULT_LOCALE: Literal["et", "ru", "en"] = "et"
    INSTANCE_TIMEZONE: str = "Europe/Tallinn"
    # The loop that sends notifications on external channels (tests call one tick directly).
    NOTIFICATIONS_DISPATCHER_ENABLED: bool = True
    # The loop that publishes reading reminders and deletes old rows (every 10 minutes).
    NOTIFICATIONS_SCHEDULER_ENABLED: bool = True
    # The maintenance calendar's publisher loop (epic E10); tests call its tick directly.
    MAINTENANCE_PUBLISHER_ENABLED: bool = True
    # The loop that opens the reading period of each new month; tests call its tick directly.
    METERS_PERIOD_OPENER_ENABLED: bool = True
    # Deliveries (and the in-app feed) older than this are deleted, and revoked bindings too.
    NOTIFICATIONS_RETENTION_DAYS: int = Field(default=180, ge=1)
    # Reminders start this many days before the local deadline day, between 09:00 and 21:00.
    READING_REMINDER_DAYS_BEFORE: int = Field(default=2, ge=0, le=28)
    # Base URL of the site, linked from every external message; required with an external channel.
    PUBLIC_BASE_URL: str = ""

    # E-mail (plugin common.email_smtp): the app is only an SMTP client of an external provider.
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    SMTP_FROM: str = ""
    # starttls: port 587; tls: implicit TLS, port 465; none: only for a local test server.
    SMTP_TLS: Literal["starttls", "tls", "none"] = "starttls"

    # Key of the HMAC over chat ids, push endpoints, link codes and unsubscribe tokens (at least
    # 32 bytes); required with common.telegram, common.webpush or common.email_smtp. Never rotate
    # it without rehashing the bindings (rotating also voids the unsubscribe links of old mail).
    NOTIFICATIONS_HASH_SECRET: SecretStr = SecretStr("")

    # Telegram (plugin common.telegram): one bot per environment; updates arrive by webhook.
    TELEGRAM_BOT_TOKEN: SecretStr = SecretStr("")
    TELEGRAM_BOT_USERNAME: str = ""
    # Telegram sends it back in X-Telegram-Bot-Api-Secret-Token: 32+ characters of [A-Za-z0-9_-].
    TELEGRAM_WEBHOOK_SECRET: SecretStr = SecretStr("")

    # WebPush (plugin common.webpush): the VAPID key pair as base64url (public: 65 bytes, private:
    # 32 bytes; `python -m src.plugins.common.webpush generate-vapid-keys`) and a contact for the
    # push services, "mailto:..." or "https://...". One key pair per environment.
    VAPID_PUBLIC_KEY: str = ""
    VAPID_PRIVATE_KEY: SecretStr = SecretStr("")
    VAPID_SUBJECT: str = ""

    # Durable domain events (docs/BACKEND_CONVENTIONS.md 2.B): the relay that publishes events a
    # crash or a failing handler left behind, and how long published events are kept (0 = always).
    DOMAIN_EVENTS_RELAY_ENABLED: bool = True
    DOMAIN_EVENTS_RETENTION_DAYS: int = Field(default=365, ge=0)

    # Uploaded files (epic E11; docs/DEPLOYMENT.md "Uploaded files"). FILES_DIR holds blobs/ and
    # tmp/; the quota is per association and set by the operator of the server.
    FILES_DIR: str = "var/files"
    FILES_QUOTA_MB: int = Field(default=2048, ge=1)
    FILES_USER_MB_PER_DAY: int = Field(default=20, ge=1)
    FILES_MIN_FREE_MB: int = Field(default=5120, ge=0)
    # Uploads while demo mode is on (only ENVIRONMENT local, dev or test): anyone can act as anyone,
    # so the demo gets a small quota and keeps files for a short time only.
    FILES_IN_DEMO: bool = False
    FILES_DEMO_QUOTA_MB: int = Field(default=100, ge=1)
    FILES_DEMO_RETENTION_HOURS: int = Field(default=24, ge=1)
    # The hourly clean-up of expired and deleted files (tests call its tick directly).
    FILES_JANITOR_ENABLED: bool = True
    # The building chat: deleting messages older than 2 hours, every minute (tests call its tick).
    CHAT_PURGE_ENABLED: bool = True
    # The public building register (epic E12): calls per installation and UTC day (S-10), and the
    # loop that reminds the board of an expiring energy certificate (tests call its tick).
    REGISTRY_CALLS_PER_DAY: int = Field(default=10, ge=1)
    REGISTRY_WATCH_ENABLED: bool = True

    # The AI layer (epic E15; docs/DEPLOYMENT.md "AI providers"). One provider plugin brings the
    # key: common.ai_google with an AI Studio key, or with Vertex AI (project, EU region and the
    # service account's JSON key as base64). Calls at once per installation, and their deadline.
    AI_GOOGLE_API_KEY: SecretStr = SecretStr("")
    AI_GOOGLE_VERTEX_PROJECT: str = ""
    AI_GOOGLE_VERTEX_LOCATION: str = ""
    AI_GOOGLE_VERTEX_CREDENTIALS_B64: SecretStr = SecretStr("")
    AI_MAX_CONCURRENT_CALLS: int = Field(default=4, ge=1, le=64)
    AI_TIMEOUT_SECONDS: float = Field(default=20.0, gt=0, le=120)
    # Translation of user content (docs/API.md section 15): the server's switch, the model, the
    # largest text at once, the quotas (charged before the call) and how long a cached
    # translation is kept. The chairman's switch is the building setting translation.enabled.
    AI_TRANSLATION_ENABLED: bool = True
    AI_TRANSLATION_MODEL: str = Field(default="gemini-3.5-flash-lite", pattern=r"^[a-z0-9.\-]+$")
    AI_TRANSLATION_MAX_CHARS: int = Field(default=12_000, ge=100, le=100_000)
    AI_TRANSLATION_USER_CALLS_PER_HOUR: int = Field(default=30, ge=1)
    AI_TRANSLATION_USER_CHARS_PER_DAY: int = Field(default=20_000, ge=1)
    # 0 = no monthly limit of the installation (an association that installs the platform itself
    # pays its own key); a hosting sets it per package. The usage is counted either way.
    AI_TRANSLATION_CHARS_PER_MONTH: int = Field(default=0, ge=0)
    AI_TRANSLATION_CACHE_DAYS: int = Field(default=30, ge=1, le=365)
    # The hourly expiry of cached translations and of the per-user AI usage older than 2 days
    # (tests call their ticks directly).
    TRANSLATION_JANITOR_ENABLED: bool = True
    AI_JANITOR_ENABLED: bool = True

    # How long a migration waits for a lock before it fails (epic E17 H6, alembic/env.py).
    MIGRATION_LOCK_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=600)

    # Health of each part (epic E17 H4, docs/API.md section 16): the key of GET /health/detail
    # (empty = the route answers 404; at least 32 bytes when set) and the loop health-probe that
    # writes to the database and the files directory and logs in to the mail server.
    HEALTH_TOKEN: SecretStr = SecretStr("")
    HEALTH_PROBES_ENABLED: bool = True

    OTEL_SERVICE_NAME: str = "apartment-platform-backend"
    # OTLP/HTTP collector base URL, e.g. "http://collector:4318". Empty disables export.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""

    @field_validator("INSTANCE_TIMEZONE")
    @classmethod
    def _timezone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown INSTANCE_TIMEZONE {value!r}") from exc
        return value

    @field_validator("PUBLIC_BASE_URL")
    @classmethod
    def _public_base_url_is_http(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith(("https://", "http://")):
            raise ValueError("PUBLIC_BASE_URL must start with https:// or http://")
        return value

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def _jwt_secret_is_strong_enough(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if raw and len(raw.encode()) < MIN_JWT_SECRET_BYTES:
            raise ValueError(f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_BYTES} bytes")
        return value

    @model_validator(mode="after")
    def _database_password_into_the_url(self) -> "Settings":
        password = self.DATABASE_PASSWORD.get_secret_value()
        if password:
            url = make_url(self.DATABASE_URL).set(password=password)
            self.DATABASE_URL = url.render_as_string(hide_password=False)
        return self

    @field_validator("HEALTH_TOKEN")
    @classmethod
    def _health_token_is_strong_enough(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if secret and len(secret.encode()) < MIN_HEALTH_TOKEN_BYTES:
            raise ValueError(f"HEALTH_TOKEN must be at least {MIN_HEALTH_TOKEN_BYTES} bytes")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

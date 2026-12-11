#!/bin/sh
# Check the installation marker, apply the migrations (rollback-safe, src/core/migrations.py),
# check and claim the marker, then start the API. A failing step ends the container with its
# exit code: 10 the marker refused, 11 a migration failed, 12 no database (docs/DEPLOYMENT.md).
set -e

# Before any migration: never migrate the database of another installation (epic E17 H5).
python -m src.core.startup migrate
# The full marker check, with the files directory; claims a new database (src/core/instance/).
python -m src.core.instance
# Demo building into an empty database, only when SEED_DEMO_DATA=true (src/app/seed.py).
python -m src.app.seed

# --limit-concurrency: past that many connections and requests at once, a new request is
# answered 503 at once instead of queueing for the database pool (audit DOS-04).
exec uvicorn src.main:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --limit-concurrency "${UVICORN_LIMIT_CONCURRENCY:-200}" \
    --proxy-headers \
    --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
    --no-access-log

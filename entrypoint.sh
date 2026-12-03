#!/bin/sh
# Apply database migrations (rollback-safe, see src/core/migrations.py), then start the API.
set -e

python -m src.core.migrations
# The installation marker: never start on the data of another installation (src/core/instance/).
python -m src.core.instance
# Demo building into an empty database, only when SEED_DEMO_DATA=true (src/app/seed.py).
python -m src.app.seed

exec uvicorn src.main:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --proxy-headers \
    --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
    --no-access-log

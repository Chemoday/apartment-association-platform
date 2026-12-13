"""The app's own lifespan on a migrated database (task 014, audit H-7): it starts, every background
loop finishes a pass without an error, it is ready, and it stops cleanly. The other tests build
the app without its lifespan.

It runs in a child process: the engine of src/core/database.py is made from DATABASE_URL at
import, and here it must point at a scratch database, with every loop switched on.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from src.core import operating
from tests.db_utils import MigratedDatabase

ROOT = Path(__file__).resolve().parents[2]
LOOPS_ON = {
    name: "true"
    for name in (
        "AUTH_CLEANUP_ENABLED",
        "AUTH_INVITATION_QUEUE_ENABLED",
        "FILES_JANITOR_ENABLED",
        "CHAT_PURGE_ENABLED",
        "TRANSLATION_JANITOR_ENABLED",
        "AI_JANITOR_ENABLED",
        "REGISTRY_WATCH_ENABLED",
        "HEALTH_PROBES_ENABLED",
        "NOTIFICATIONS_DISPATCHER_ENABLED",
        "NOTIFICATIONS_SCHEDULER_ENABLED",
        "MAINTENANCE_PUBLISHER_ENABLED",
        "METERS_PERIOD_OPENER_ENABLED",
        "DOMAIN_EVENTS_RELAY_ENABLED",
    )
}
CHILD = """
import asyncio, json
from httpx import ASGITransport, AsyncClient
from src.core.heartbeat import snapshot
from src.main import app  # what uvicorn runs

# operating-mode waits REFRESH_SECONDS before its first pass; it is checked by running at all.
FIRST_PASS_LATER = {"operating-mode"}

async def main():
    async with app.router.lifespan_context(app):
        async with asyncio.timeout(60):  # until every loop has finished a pass without an error
            while True:
                states = {s.name: s.last_success_age_seconds for s in snapshot()}
                waiting = [
                    n for n, age in states.items() if age is None and n not in FIRST_PASS_LATER
                ]
                if states and not waiting:
                    break
                await asyncio.sleep(0.1)
        running = sorted(t.get_name() for t in asyncio.all_tasks() if not t.done())
        failed = [t.get_name() for t in asyncio.all_tasks() if t.done() and not t.cancelled()]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            ready = (await client.get("/health/ready")).status_code
    me = asyncio.current_task()
    left = sorted(t.get_name() for t in asyncio.all_tasks() if t is not me and not t.done())
    outcome = {"running": running, "beat": sorted(states), "failed": failed, "ready": ready,
               "left": left}
    print("RESULT " + json.dumps(outcome))

asyncio.run(main())
"""


async def test_the_app_starts_runs_every_loop_is_ready_and_stops_cleanly(
    migrated_database: MigratedDatabase, tmp_path: Path
) -> None:
    async with migrated_database() as url:
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", CHILD],
            cwd=ROOT,
            env={
                **os.environ,
                **LOOPS_ON,
                "DATABASE_URL": url,
                "FILES_DIR": str(tmp_path / "files"),
            },
            capture_output=True,
            text=True,
            timeout=120,
        )

    lines = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    assert result.returncode == 0 and lines, result.stderr[-3000:]
    outcome = json.loads(lines[-1].removeprefix("RESULT "))
    every_loop = operating.PAUSED_IN_READ_ONLY | operating.RUNNING_IN_READ_ONLY
    assert every_loop <= set(outcome["running"]), every_loop - set(outcome["running"])
    assert every_loop <= set(outcome["beat"])  # each finished a pass (a failing one never beats)
    assert outcome["failed"] == []
    errors = [line for line in result.stdout.splitlines() if '"level": "error"' in line]
    assert errors == [], errors[:3]
    assert outcome["ready"] == 200
    assert not set(outcome["left"]) & every_loop  # shutdown ended every loop

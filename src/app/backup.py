"""The parts of a backup that depend on the schema (epic E13 R6, docs/DEPLOYMENT.md "Backups").

    python -m src.app.backup dump-options
        the options of pg_dump for this release, one per line (what the dump leaves out);
    python -m src.app.backup check --files-list <path>
        against DATABASE_URL (a database restored from a backup): counts of the main tables and
        every core_files row not deleted against the files snapshot of the same run, as JSON;
    python -m src.app.backup knows-revision <revision>
        whether this release can run on a database at that migration (a revision of its own):
        exit code 0, else 3. install.sh --restore never installs a release older than a backup.

Run by deploy/host/aap-backup.sh in a one-off container of the release, so a schema change and
its backup logic always come together. Like seed.py this is a composition root: it reads tables
of several modules with plain SQL. The report holds counts and ids of missing blobs only, never
personal data. Exit codes: 0 complete, 2 usage, 3 incomplete (a file row without its blob, or no
building).
"""

import argparse
import asyncio
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import text

from src.core.config import settings
from src.core.database import build_engine
from src.core.migrations import image_revisions
from src.core.telemetry import configure_logging

# Chat messages live 2 hours by promise (docs/SCHEMA.md section 14): never in a backup. Nor the
# operating mode: a restored installation starts writable and without a maintenance notice.
DUMP_OPTIONS = (
    "--exclude-table-data=chat_messages",
    "--exclude-table-data=core_operating_mode",
)
COUNTED_TABLES = (
    "property_buildings",
    "property_apartments",
    "core_users",
    "meters_devices",
    "meters_readings",
    "core_files",
)
# A stored variant of a file (an empty directory of an id does not count).
BLOB_VARIANT = re.compile(r"(?:^|/)blobs/[0-9a-f]{2}/([0-9a-f-]{36})/[^/]+$")
EXIT_COMPLETE = 0
EXIT_USAGE = 2
EXIT_INCOMPLETE = 3
EXIT_UNKNOWN_REVISION = 3  # knows-revision: a database newer than this release
MISSING_SHOWN = 20


@dataclass
class CheckReport:
    schema: str = "backup-check/1"
    tables: dict[str, int] = field(default_factory=dict)
    file_rows: int = 0
    files_missing: int = 0
    missing_ids: list[str] = field(default_factory=list)  # the first few, for a look by hand

    @property
    def complete(self) -> bool:
        return self.files_missing == 0 and self.tables.get("property_buildings", 0) > 0


def blob_ids(paths: list[str]) -> set[str]:
    """The file ids with at least one variant in the files snapshot (`blobs/<2>/<id>/<variant>`)."""
    found = set()
    for path in paths:
        match = BLOB_VARIANT.search(path.strip())
        if match:
            found.add(match.group(1))
    return found


async def check(database_url: str, paths: list[str]) -> CheckReport:
    report = CheckReport()
    engine = build_engine(database_url)
    try:
        async with engine.connect() as connection:
            for table in COUNTED_TABLES:
                report.tables[table] = await connection.scalar(
                    text(f"SELECT count(*) FROM {table}")  # a fixed list, never input
                )
            # Not the deleted ones: the janitor may erase a blob before its row, between the
            # dump and the files snapshot.
            rows = (
                await connection.execute(text("SELECT id FROM core_files WHERE deleted_at IS NULL"))
            ).scalars()
            ids = sorted(str(file_id) for file_id in rows)
    finally:
        await engine.dispose()
    present = blob_ids(paths)
    missing = [file_id for file_id in ids if file_id not in present]
    report.file_rows = len(ids)
    report.files_missing = len(missing)
    report.missing_ids = missing[:MISSING_SHOWN]
    return report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.app.backup")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("dump-options")
    checking = commands.add_parser("check")
    checking.add_argument("--files-list", type=Path, required=True)
    knowing = commands.add_parser("knows-revision")
    knowing.add_argument("revision")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    if args.command == "dump-options":
        print("\n".join(DUMP_OPTIONS))
        return EXIT_COMPLETE
    if args.command == "knows-revision":
        return EXIT_COMPLETE if args.revision in image_revisions() else EXIT_UNKNOWN_REVISION
    configure_logging(level=settings.LOG_LEVEL, json_logs=settings.LOG_JSON)
    paths = args.files_list.read_text(encoding="utf-8").splitlines()
    report = asyncio.run(check(settings.DATABASE_URL, paths))
    print(json.dumps({**asdict(report), "complete": report.complete}))
    return EXIT_COMPLETE if report.complete else EXIT_INCOMPLETE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

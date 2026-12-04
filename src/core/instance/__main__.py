"""The startup step of entrypoint.sh:  python -m src.core.instance [show]

A module of its own, so that `python -m` never runs the model module as __main__: that would
define core_instance a second time as soon as anything imports src.core.instance (module
property, for one, imports it).
"""

import asyncio
import json
import sys

import structlog

from src.core.config import settings
from src.core.database import DatabaseUnreachable
from src.core.exit_codes import EXIT_DATABASE_UNREACHABLE, EXIT_MARKER_REFUSED
from src.core.instance import InstanceRefused, describe, run_check
from src.core.telemetry import configure_logging

logger = structlog.get_logger("src.core.instance")


def main(argv: list[str]) -> int:
    configure_logging(level=settings.LOG_LEVEL, json_logs=settings.LOG_JSON)
    if argv == ["show"]:
        print(json.dumps(asyncio.run(describe(settings))))
        return 0
    if argv:
        print("usage: python -m src.core.instance [show]", file=sys.stderr)
        return 2
    try:
        marker = asyncio.run(run_check(settings))
    except InstanceRefused as refused:
        logger.error("instance_check_refused", reason=refused.reason.value, found=refused.found)
        return EXIT_MARKER_REFUSED
    except DatabaseUnreachable as unreachable:  # no connection; any other error keeps exit 1
        logger.error("database_unreachable", error_type=type(unreachable.__cause__).__name__)
        return EXIT_DATABASE_UNREACHABLE
    logger.info(
        "instance_claimed" if marker.claimed_now else "instance_checked",
        instance_id=marker.instance_id,
        demo=marker.demo,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

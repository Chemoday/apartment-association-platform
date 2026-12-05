"""Exit codes of the start-up steps and of the operator commands (docs/CONTRACT.md sections 4
and 5; epic E17 H6, H9).

The start-up steps: `entrypoint.sh` passes them on, and `deploy.sh` reads them from its migration
step; an error the start-up did not expect ends with Python's own code 1 and its traceback. The
operator commands (src/core/cli.py) use 1 to 5 and 12, the same for every command.
"""

EXIT_OK = 0
# The operator commands.
EXIT_REFUSED = 1
EXIT_INVALID = 2
EXIT_UNAVAILABLE = 3
EXIT_NOT_CONFIGURED = 4
EXIT_FAILED = 5
# The start-up steps (12 also for the operator commands).
EXIT_MARKER_REFUSED = 10
EXIT_MIGRATION_FAILED = 11
EXIT_DATABASE_UNREACHABLE = 12

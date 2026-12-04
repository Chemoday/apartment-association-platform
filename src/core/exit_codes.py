"""Exit codes of the start-up steps (docs/DEPLOYMENT.md "The installation marker", epic E17 H6).

`entrypoint.sh` passes them on, and `deploy.sh` reads them from its migration step. Anything else
(an error the start-up did not expect) ends with Python's own code 1 and its traceback.
"""

EXIT_OK = 0
EXIT_MARKER_REFUSED = 10
EXIT_MIGRATION_FAILED = 11
EXIT_DATABASE_UNREACHABLE = 12

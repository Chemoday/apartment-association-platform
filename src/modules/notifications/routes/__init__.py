"""The routes and send-time checks of every notification event, one file per source module
(docs/ARCHITECTURE.md 3.6). Importing this package registers them in `routing`."""

from src.modules.notifications.routes import (  # noqa: F401
    auth,
    communication,
    files,
    governance,
    issues,
    maintenance,
    meters,
    property,
)

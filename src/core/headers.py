"""Response headers every answer carries (docs/ARCHITECTURE.md 4.8)."""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HEADERS = (
    # A sign-in link page never leaks its URL to another site (the token is in the fragment, which
    # browsers do not send anyway; this closes the rest).
    (b"referrer-policy", b"no-referrer"),
    # A stored file (a photo, a document) is never run as another type than it is sent as.
    (b"x-content-type-options", b"nosniff"),
    # Another site cannot frame the app and trick a signed-in chairman into a click
    # (clickjacking); the app may still frame its own pages and documents. Both headers: the
    # older one for older browsers.
    (b"x-frame-options", b"SAMEORIGIN"),
)

# What the served client may load (task 012, audit H-4): only this origin. Photos are previewed
# and compressed in the browser through blob: URLs and a blob: worker; the build embeds small font
# subsets as data:. No plugins, no <base>, forms only to this origin, framing only by the app
# itself. Checked against the built client: no inline script, no inline style attribute, no eval,
# no outside host, no data: image (Vue sets styles through the CSSOM, which style-src does not
# limit). What it means for the client: docs/FRONTEND_GUIDE.md section 28. A file answer brings
# its own, stricter policy (sandbox), which this one never replaces.
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
    "font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; manifest-src 'self'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)
# The API's documentation pages (docs_url and redoc_url of src/main.py: ENVIRONMENT local, dev
# and test only) load their scripts from a CDN and inline: they keep only the rule against framing.
DOCS_CSP = "frame-ancestors 'self'"
_DOCS_PATHS = ("/docs", "/redoc")
_APP_CSP_BYTES = APP_CSP.encode()
_DOCS_CSP_BYTES = DOCS_CSP.encode()


def _csp(path: str) -> bytes:
    docs = any(path == prefix or path.startswith(prefix + "/") for prefix in _DOCS_PATHS)
    return _DOCS_CSP_BYTES if docs else _APP_CSP_BYTES


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {name.lower() for name, _ in message.get("headers", [])}
                headers = (*_HEADERS, (b"content-security-policy", _csp(scope.get("path", ""))))
                extra = [(name, value) for name, value in headers if name not in names]
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        await self.app(scope, receive, send_with_headers)

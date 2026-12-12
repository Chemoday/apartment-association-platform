"""Bounded outbound requests of plugins (docs/ARCHITECTURE.md 13 and 17).

Only the hosts a caller allows, https only, no redirects, one deadline for the whole exchange, a
capped response read as a stream, a generic User-Agent without data of the association or the
user. Errors carry no provider text and no URL (a URL can hold a query), and never the headers
(they can hold a key).
"""

import asyncio
import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx

TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 5_000_000
USER_AGENT = "apartment-association-platform"


class OutboundError(Exception):
    """The source did not answer usably: network, timeout, size, status or not JSON."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


async def get_json(
    url: str,
    params: dict[str, str],
    allowed_hosts: frozenset[str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, Any]:
    """GET `url` and return (status, parsed JSON); raise OutboundError otherwise.

    A 4xx answer with a JSON body is returned (the caller decides, e.g. "not found"); a 5xx, a
    body that is not JSON or is larger than MAX_RESPONSE_BYTES raises.
    """
    return await _json_exchange(
        "GET", url, allowed_hosts, transport, TIMEOUT_SECONDS, params=params
    )


async def post_json(
    url: str,
    allowed_hosts: frozenset[str],
    *,
    json_body: Mapping[str, Any] | None = None,
    form: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    deadline_seconds: float = TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, Any]:
    """POST a JSON body (or a form) to `url` and return (status, parsed JSON), like get_json.

    `headers` may carry a credential; it is never logged nor part of an error.
    """
    return await _json_exchange(
        "POST",
        url,
        allowed_hosts,
        transport,
        deadline_seconds,
        json_body=json_body,
        form=form,
        headers=headers,
    )


async def post_status(
    url: str,
    host_allowed: Callable[[str], bool],
    *,
    content: bytes,
    headers: Mapping[str, str] | None = None,
    deadline_seconds: float = TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """POST raw bytes to `url` and return only the status, of any value (a redirect is not
    followed): the body of the answer is never read. For a service that answers with its status
    alone (a push service); raise OutboundError when the host is not allowed or it does not answer.

    It checks only https and `host_allowed`: the caller validates the whole address first (port,
    user info, IP literals; WebPush: is_allowed_endpoint).
    """
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError):
        raise OutboundError("HOST_NOT_ALLOWED") from None
    if parsed.scheme != "https" or not host_allowed(parsed.host):
        raise OutboundError("HOST_NOT_ALLOWED")
    try:
        async with asyncio.timeout(deadline_seconds):
            async with (
                _client(transport, deadline_seconds) as client,
                client.stream("POST", url, content=content, headers=dict(headers or {})) as answer,
            ):
                return answer.status_code
    except TimeoutError:
        raise OutboundError("UNREACHABLE") from None
    except (httpx.HTTPError, httpx.InvalidURL):  # the text may hold the URL
        raise OutboundError("UNREACHABLE") from None


def _client(
    transport: httpx.AsyncBaseTransport | None, deadline_seconds: float, accept: str = "*/*"
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=deadline_seconds,
        follow_redirects=False,
        transport=transport,
        # identity: a size cap counts what arrives (get_json, post_json), no compressed bomb is
        # inflated
        headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Encoding": "identity"},
    )


async def _json_exchange(
    method: str,
    url: str,
    allowed_hosts: frozenset[str],
    transport: httpx.AsyncBaseTransport | None,
    deadline_seconds: float,
    **request: Any,
) -> tuple[int, Any]:
    try:
        host = httpx.URL(url).host
    except (httpx.InvalidURL, ValueError):  # e.g. a credential in the path that is no URL text
        raise OutboundError("HOST_NOT_ALLOWED") from None
    if host not in allowed_hosts or not url.startswith("https://"):
        raise OutboundError("HOST_NOT_ALLOWED")
    try:
        # One deadline for the whole exchange: httpx's timeout is per phase, so a source that
        # trickles bytes would otherwise keep the request open.
        async with asyncio.timeout(deadline_seconds):
            status, raw = await _exchange(method, url, transport, deadline_seconds, **request)
    except TimeoutError:
        raise OutboundError("UNREACHABLE") from None
    if status >= 500 or 300 <= status < 400:
        raise OutboundError("BAD_STATUS", status)
    try:
        return status, json.loads(raw)
    except (ValueError, RecursionError):
        if 400 <= status < 500:
            return status, None  # the caller still sees the status (e.g. not found)
        raise OutboundError("NOT_JSON", status) from None


async def _exchange(
    method: str,
    url: str,
    transport: httpx.AsyncBaseTransport | None,
    deadline_seconds: float,
    *,
    params: dict[str, str] | None = None,
    json_body: Mapping[str, Any] | None = None,
    form: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, bytes]:
    try:
        async with _client(transport, deadline_seconds, "application/json") as client:
            async with client.stream(
                method,
                url,
                params=params,
                json=json_body,
                data=form,
                headers=dict(headers or {}),
            ) as response:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_raw():
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise OutboundError("TOO_LARGE", response.status_code)
                    chunks.append(chunk)
                if response.headers.get("content-encoding", "identity") not in ("identity", ""):
                    raise OutboundError("ENCODED", response.status_code)
                return response.status_code, b"".join(chunks)
    except (httpx.HTTPError, httpx.InvalidURL):  # timeouts, connection errors; the text may hold
        raise OutboundError("UNREACHABLE") from None  # the URL

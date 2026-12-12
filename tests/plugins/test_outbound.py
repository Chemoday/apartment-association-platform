"""Bounded outbound requests of register plugins (docs/ARCHITECTURE.md 13), without the network."""

import asyncio
import gzip
import json

import httpx
import pytest

from src.plugins import outbound
from src.plugins.outbound import OutboundError, get_json, post_json
from tests.plugins.streams import streamed

URL = "https://register.example/api"
HOSTS = frozenset({"register.example"})


def transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def test_a_json_answer_and_the_headers_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(200, json_body={"ok": True})

    assert await get_json(URL, {"a": "b"}, HOSTS, transport(handler)) == (200, {"ok": True})
    (request,) = seen
    assert request.headers["accept-encoding"] == "identity"
    assert request.headers["user-agent"] == "apartment-association-platform"


@pytest.mark.parametrize(
    "url", ["https://elsewhere.example/api", "http://register.example/api", "file:///etc/passwd"]
)
async def test_only_allowed_hosts_over_https(url: str) -> None:
    with pytest.raises(OutboundError) as caught:
        await get_json(url, {}, HOSTS, transport(lambda request: streamed(200, json_body={})))
    assert caught.value.reason == "HOST_NOT_ALLOWED"


async def test_a_client_error_without_json_still_gives_the_status() -> None:
    answer = await get_json(
        URL, {}, HOSTS, transport(lambda request: streamed(404, text="<html>no</html>"))
    )
    assert answer == (404, None)


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (streamed(200, text="<html>maintenance</html>"), "NOT_JSON"),
        (streamed(200, text="[" * 100_000 + "]" * 100_000), "NOT_JSON"),
        (streamed(503, json_body={}), "BAD_STATUS"),
        (streamed(301, headers={"location": "https://register.example/x"}), "BAD_STATUS"),
        (
            streamed(
                200,
                content=gzip.compress(json.dumps({"a": 1}).encode()),
                headers={"content-encoding": "gzip"},
            ),
            "ENCODED",
        ),
        (streamed(200, content=b" " * (outbound.MAX_RESPONSE_BYTES + 1)), "TOO_LARGE"),
    ],
)
async def test_unusable_answers_raise(response: httpx.Response, reason: str) -> None:
    with pytest.raises(OutboundError) as caught:
        await get_json(URL, {}, HOSTS, transport(lambda request: response))
    assert caught.value.reason == reason


async def test_a_network_error_raises_without_the_url() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)

    with pytest.raises(OutboundError) as caught:
        await get_json(URL, {"address": "Secret 1"}, HOSTS, transport(fail))
    assert caught.value.reason == "UNREACHABLE"
    assert "Secret" not in str(caught.value) and caught.value.__cause__ is None


async def test_one_deadline_for_a_source_that_trickles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound, "TIMEOUT_SECONDS", 0.2)

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(100):
                await asyncio.sleep(0.05)  # every chunk well within a per-read timeout
                yield b" "

    with pytest.raises(OutboundError) as caught:
        await get_json(
            URL, {}, HOSTS, transport(lambda request: httpx.Response(200, stream=Trickle()))
        )
    assert caught.value.reason == "UNREACHABLE"


# --- POST (the AI providers, epic E15) ----------------------------------------------------------


async def test_post_sends_json_and_the_headers_of_the_caller() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(200, json_body={"ok": 1})

    answer = await post_json(
        URL,
        HOSTS,
        json_body={"a": "\u00e4"},
        headers={"x-goog-api-key": "secret"},
        transport=transport(handler),
    )

    assert answer == (200, {"ok": 1})
    (request,) = seen
    assert request.method == "POST"
    assert json.loads(request.content) == {"a": "\u00e4"}
    assert request.headers["x-goog-api-key"] == "secret"
    assert "secret" not in str(request.url)


async def test_post_sends_a_form() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(200, json_body={})

    await post_json(URL, HOSTS, form={"grant_type": "x"}, transport=transport(handler))

    assert seen[0].content == b"grant_type=x"
    assert seen[0].headers["content-type"] == "application/x-www-form-urlencoded"


async def test_post_only_to_allowed_hosts_and_with_its_own_deadline() -> None:
    with pytest.raises(OutboundError) as caught:
        await post_json("https://elsewhere.example/x", HOSTS, json_body={})
    assert caught.value.reason == "HOST_NOT_ALLOWED"

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return streamed(200, json_body={})

    with pytest.raises(OutboundError) as caught:
        await post_json(URL, HOSTS, json_body={}, deadline_seconds=0.1, transport=transport(slow))
    assert caught.value.reason == "UNREACHABLE"


# --- post_status (a push service: only the status counts) ---------------------------------------


def _push_host(host: str) -> bool:
    return host == "register.example"


async def test_post_status_returns_any_status_and_sends_the_bytes() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return streamed(307, headers={"location": "https://169.254.169.254/"})

    status = await outbound.post_status(
        URL, _push_host, content=b"\x01\x02", headers={"TTL": "60"}, transport=transport(handler)
    )

    assert status == 307  # a redirect is the caller's to judge, never followed
    (request,) = seen
    assert request.content == b"\x01\x02" and request.headers["ttl"] == "60"


@pytest.mark.parametrize(
    "url", ["https://elsewhere.example/x", "http://register.example/x", "https://[::1/x"]
)
async def test_post_status_only_to_allowed_hosts_over_https(url: str) -> None:
    with pytest.raises(OutboundError) as caught:
        await outbound.post_status(
            url, _push_host, content=b"", transport=transport(lambda r: streamed(201))
        )
    assert caught.value.reason == "HOST_NOT_ALLOWED"


async def test_post_status_hides_a_network_error_behind_a_reason() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"no route to {request.url}", request=request)

    with pytest.raises(OutboundError) as caught:
        await outbound.post_status(URL, _push_host, content=b"", transport=transport(broken))
    assert caught.value.reason == "UNREACHABLE"
    assert "register.example" not in str(caught.value)

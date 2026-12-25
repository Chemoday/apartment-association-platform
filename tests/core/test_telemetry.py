import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.core.telemetry import (
    REDACTED,
    PIIScrubbingSpanExporter,
    _scrub_attributes,
    add_otel_trace_context,
    mask_pii_text,
    scrub_pii,
)


def test_scrub_pii_redacts_sensitive_keys_at_any_depth() -> None:
    payload = {
        "user_id": "5b1f0c2e-8d6a-4a57-9c1e-2f3d4b5a6c7d",
        "full_name": "Ivan Petrov",
        "author": {"email": "ivan@example.com", "phone": "+372 5555 1234", "apartment": "14"},
        "identities": [{"provider": "ee_smart_id", "subject_hash": "abc123"}],
        "Authorization": "Bearer abc.def.ghi",
        "secret_data": "$2b$12$hash",
    }

    scrubbed = scrub_pii(payload)

    assert scrubbed == {
        "user_id": "5b1f0c2e-8d6a-4a57-9c1e-2f3d4b5a6c7d",
        "full_name": REDACTED,
        "author": {"email": REDACTED, "phone": REDACTED, "apartment": "14"},
        "identities": [{"provider": "ee_smart_id", "subject_hash": REDACTED}],
        "Authorization": REDACTED,
        "secret_data": REDACTED,
    }
    assert payload["full_name"] == "Ivan Petrov", "input must not be mutated"


def test_mask_pii_text_masks_emails_phones_and_estonian_id_codes() -> None:
    text = (
        "user ivan.petrov@example.com (url-encoded: ivan%40example.com), "
        "phone +372 5555 1234, isikukood 38501011234"
    )

    masked = mask_pii_text(text)

    assert "ivan.petrov@example.com" not in masked
    assert "ivan%40example.com" not in masked
    assert "5555 1234" not in masked
    assert "38501011234" not in masked
    assert masked.count(REDACTED) == 4


def test_mask_pii_text_keeps_meter_values_ids_and_paths() -> None:
    text = (
        "POST /api/v1/meters/readings value=1254.000 delta=1130.000 "
        "trace=4bf92f3577b34da6a3ce929d0e0e4736 period=2026-10"
    )

    assert mask_pii_text(text) == text


@pytest.mark.parametrize(
    "run", ["a", "a.", "1", "a@", "%40", "1:", "+1 ", "&token=x", "token", "/secret"], ids=repr
)
def test_mask_pii_text_stays_linear_on_a_long_run(run: str) -> None:
    # Every request path is scrubbed: a quadratic pattern let one 16 000-character path block
    # the event loop for over a second (audit RT-02). Linear, it takes a few milliseconds.
    text = (run * 16_000)[:16_000]
    started = time.perf_counter()
    mask_pii_text(text)
    assert time.perf_counter() - started < 0.1


def test_mask_pii_text_still_masks_an_address_inside_a_long_run() -> None:
    text = "x" * 5000 + " ivan.petrov@example.com " + "1" * 5000 + ":" + "A" * 35

    masked = mask_pii_text(text)

    assert "ivan.petrov@example.com" not in masked
    assert masked.count(REDACTED) == 2


@pytest.mark.parametrize(
    "text", ["a@b.com%20c@d.com", "a@b.com+c@d.com", "/x/a@b.ee_c@d.ee"], ids=repr
)
def test_mask_pii_text_masks_an_address_right_after_another(text: str) -> None:
    masked = mask_pii_text(text)

    assert "@" not in masked
    assert masked.count(REDACTED) == 2


def test_mask_pii_text_redacts_only_the_values_of_sensitive_query_names() -> None:
    text = "/u?token=abc&page=2;Api-Key=zz&title=Ivan%20Petrov#top"

    assert mask_pii_text(text) == (
        f"/u?token={REDACTED}&page=2;Api-Key={REDACTED}&title={REDACTED}#top"
    )


def test_add_otel_trace_context_injects_ids_only_inside_a_span() -> None:
    assert add_otel_trace_context(None, "info", {"event": "outside"}) == {"event": "outside"}

    tracer = TracerProvider().get_tracer(__name__)
    with tracer.start_as_current_span("unit-test") as span:
        event_dict = add_otel_trace_context(None, "info", {"event": "inside"})
        expected_trace_id = format(span.get_span_context().trace_id, "032x")
        expected_span_id = format(span.get_span_context().span_id, "016x")

    assert event_dict["trace_id"] == expected_trace_id
    assert event_dict["span_id"] == expected_span_id


def test_span_exporter_never_exports_pii_in_attributes_events_or_status() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(PIIScrubbingSpanExporter(exporter)))
    tracer = provider.get_tracer(__name__)

    try:
        with tracer.start_as_current_span(
            "submit reading",
            attributes={
                "user.email": "ivan@example.com",
                "url.query": "email=ivan%40example.com&period=2026-10",
                "meter.value": "1254.000",
            },
        ) as span:
            span.add_event("lookup", {"user.full_name": "Ivan Petrov", "apartment": "14"})
            raise ValueError("duplicate key (email)=(ivan@example.com)")
    except ValueError:
        pass

    (exported,) = exporter.get_finished_spans()
    assert exported.attributes["user.email"] == REDACTED
    assert exported.attributes["url.query"] == f"email={REDACTED}&period=2026-10"
    assert exported.attributes["meter.value"] == "1254.000"
    lookup = next(e for e in exported.events if e.name == "lookup")
    assert lookup.attributes == {"user.full_name": REDACTED, "apartment": "14"}
    exception = next(e for e in exported.events if e.name == "exception")
    assert "ivan@example.com" not in exception.attributes["exception.message"]
    assert "ivan@example.com" not in (exported.status.description or "")
    assert exported.context.trace_id == span.get_span_context().trace_id


def test_mask_pii_text_masks_telegram_bot_tokens() -> None:
    token = "123456789:AAFakeTokenForTelemetryTests_012345678"
    url = f"https://api.telegram.org/bot{token}/sendMessage"

    assert token not in mask_pii_text(f"POST {url} failed")


def test_httpx_request_logs_are_silenced(app) -> None:
    import logging

    # Bot API URLs carry the token, and httpx logs every URL at INFO.
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


def test_push_endpoints_and_keys_are_redacted() -> None:
    scrubbed = scrub_pii({"endpoint": "https://fcm.googleapis.com/fcm/send/x", "p256dh": "BC"})

    assert scrubbed == {"endpoint": REDACTED, "p256dh": REDACTED}


def test_a_token_in_a_query_string_is_redacted_from_the_request_span() -> None:
    """The unsubscribe link (N8) carries its token in the query string; the ASGI instrumentation
    copies the whole URL into the span (http.url, http.target, url.query)."""
    from opentelemetry.instrumentation.asgi import collect_request_attributes

    token = "Ab0_-Ab0_-Ab0_-Ab0_-Ab0_-Ab0_-Ab0_-Ab0_-xyz"
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "server": ("kyu.example.test", 443),
        "path": "/api/v1/notifications/unsubscribe",
        "raw_path": b"/api/v1/notifications/unsubscribe",
        "query_string": f"token={token}&utm=1".encode(),
        "headers": [],
        "client": ("198.51.100.1", 4000),
    }

    scrubbed = _scrub_attributes(collect_request_attributes(scope))

    assert token not in repr(scrubbed)
    assert any(REDACTED in str(value) for value in scrubbed.values())
    assert "utm=1" in repr(scrubbed), "other parameters stay readable"
    assert mask_pii_text("/feed?unread_only=false&limit=50") == "/feed?unread_only=false&limit=50"


@pytest.mark.parametrize(
    "phone",
    ["+372 (555) 12345", "+(372) 5551234", "%2B37255512345", "%2B372%20555%2012345",
     "%2b372+555+12345", "+372%20%28555%29%2012345", "+372.5555.1234",
     "+372/5555/1234"],
)  # fmt: skip
def test_phones_with_brackets_or_percent_encoding_are_masked(phone: str) -> None:
    assert mask_pii_text(f"/search?q={phone}&limit=5") == f"/search?q={REDACTED}&limit=5"


@pytest.mark.parametrize("key", ["http.url", "http.target", "url.full", "url.query"])
def test_a_decoded_value_in_a_url_attribute_is_redacted_to_its_end(key: str) -> None:
    query = "audience=ALL&title=Leping A&B; Ivan Petrov #2 Tamm&limit=5"

    scrubbed = _scrub_attributes({key: query if key == "url.query" else f"/documents?{query}"})

    assert str(scrubbed[key]).endswith(f"audience=ALL&title={REDACTED}&limit=5")


def test_an_encoded_parameter_name_is_recognised() -> None:
    assert mask_pii_text("/documents?%74itle=Petrov") == f"/documents?%74itle={REDACTED}"


@pytest.mark.parametrize("run", ["&a", "a=", "&", "?", "&title=", "+1", "%2B1", "%20"], ids=repr)
def test_scrubbing_a_long_url_stays_linear(run: str) -> None:
    text = (run * 16_000)[:16_000]
    started = time.perf_counter()
    _scrub_attributes({"http.url": text})
    assert time.perf_counter() - started < 0.2

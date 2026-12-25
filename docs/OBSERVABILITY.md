# Observability

What the backend tells an operator about itself. The health of each part, behind a key, is
`GET /health/detail` (docs/API.md section 16, docs/DEPLOYMENT.md "Health of each part").

## 1. One `trace_id` across the answer, the logs and the traces

- **Every answer** carries the header `X-Trace-Id`, and a `500` body carries `trace_id` too, so
  one id leads from a person's error message to everything that request did.
- **Logs** are JSON lines on standard output (`docker logs aap-<env>-backend-1`, `aap-site` on
  an association's own server): one `http_request` line per request with its `trace_id`, method,
  route, status and duration (the two polling routes of the chat log only when the answer is not
  200 or 304), and on a failure `unhandled_exception` with the scrubbed traceback (the innermost
  frame names the file and line). Find a request with
  `docker logs aap-<env>-backend-1 2>&1 | grep <trace_id>`.
- **Traces, metrics and log records** leave the process only to an OTLP collector: set
  `OTEL_EXPORTER_OTLP_ENDPOINT` (an OTLP/HTTP base URL, e.g. `http://collector:4318`) and the
  backend exports them there (`src/core/telemetry.py`); empty, nothing is exported. No collector
  ships with the backend: point the setting at your own where you run the container yourself
  (for example in a local `docker-compose.override.yml`). A deployed environment does not pass
  the setting today; exporting from one is a change to `deploy/` and `install/`.
- **Metrics** include `http.server.duration` (a histogram in milliseconds by route template,
  method and status code; a Prometheus backend shows it as `http_server_duration_milliseconds`).

**Domain events** (docs/BACKEND_CONVENTIONS.md 2.B): every event is stored in `core_domain_events`
with the request's `traceparent`, so an event the relay publishes later still appears in the
request's trace (span `domain_event_relay <EventName>`). Metrics:
`domain_events.oldest_unpublished_age` (seconds; it should stay near 0, a growing value means the
relay or a subscriber is stuck) and `domain_events.failed` (events given up after 10 attempts,
also logged as `domain_event_gave_up`).

**No PII in telemetry.** The backend scrubs every span, JSON log line and exported log record
(`src/core/telemetry.py`; exported log records keep only the scrubbed JSON body plus logger name
and code location). Values of sensitive keys are redacted wherever the key appears, also as a
query parameter inside a URL (`http.url`, `http.target`, `url.query`; up to the next `&name=`,
because the instrumentation decodes the values): names, contacts, tokens,
and free text people write, such as a document's `title`, which travels in the upload's query
string. Metrics carry route templates, methods and status codes only. The request log line
carries the route template; a path no route matched is the client's own text, so only its first
256 characters are logged. The scrubbing patterns run in linear time, so a long path or text
cannot block the event loop. Covered by
`tests/core/test_telemetry.py` and `tests/core/test_telemetry_export.py`.

## Join requests on paper (epic E13 R4c)

The public join page has no per-building limit (it would let any visitor block every owner), so
abuse shows only in the logs: `auth_join_request_submitted` (ids only) per request, and a warning
`auth_join_requests_many` with the building id and the count when the waiting requests of a
building exceed its number of apartments. That warning is worth a look by the operator: someone
may be trying codes, or a sheet was copied. The per-IP limit (20 lookups and submits per hour)
answers `429` as usual.

## Known limits

- `LoggingHandler` of `opentelemetry-sdk` is deprecated in favour of
  `opentelemetry-instrumentation-logging`; switch when that package is added.
- No collector, dashboard or alert ships with the backend. On a server an uptime monitor
  outside the host reads `GET /health/detail` with its key (epic E17: docs/API.md section 16,
  docs/DEPLOYMENT.md "Health of each part"): the database, migrations, marker, each background
  loop, the outbox and probes that really write to the database, the files directory and log in
  to the mail server.

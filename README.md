# Signed Webhook Inbox

A compact FastAPI service that authenticates incoming webhooks and records a durable receipt exactly once per event ID, even when a sender retries concurrently. It is designed as a reference implementation for integrating internal billing, order, and automation services without storing their raw payloads.

## Why this exists

Most webhook delivery systems provide at-least-once delivery. A receiver must distinguish a legitimate retry from a conflicting reuse of the event ID, reject forged requests, and remain consistent across process restarts. This inbox demonstrates those properties without requiring a message broker, cloud account, or third-party API.

This is a **receipt service**, not a queue or business-event processor. It does not claim exactly-once execution of downstream side effects.

## Architecture

```mermaid
flowchart LR
    A["Webhook sender"] --> B["FastAPI: bounded request body"]
    B --> C["HMAC + timestamp verification"]
    C --> D["JSON envelope validation"]
    D --> E[("SQLite: atomic unique event ID")]
    E --> F["201 accepted / 200 duplicate / 409 conflict"]
    E --> G["Local operator CLI"]
```

- HMAC-SHA256 over the version, timestamp, event ID, and original request bytes, verified in constant time.
- Configurable timestamp tolerance against stale or excessively future-dated signatures.
- SQLite transactions and a unique primary key for idempotent retry handling.
- Stored metadata: event ID, type, SHA-256 body digest, and first receipt time. The raw payload is never written to the database.
- Maximum streamed body size, strict JSON envelope validation, generic authentication/store errors, and no public receipt-listing endpoint.

## Quick start

Requires Python 3.11+ and a local terminal. Run these commands from the repository root (Bash):

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export WEBHOOK_SECRET_HEX="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python -m uvicorn webhook_inbox.api:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Keep the generated environment variable available to the sender in a second terminal. For a local demonstration, you can start the server in the background in the same shell instead, appending `&` and stopping it afterward. Never commit a real secret or print it in shared logs.

```bash
python -m examples.send_event --event-id demo-invoice-001
python -m examples.send_event --event-id demo-invoice-001
python -m webhook_inbox.cli recent
```

For a fresh database the first two commands return:

```text
201 {"status":"accepted","event_id":"demo-invoice-001"}
200 {"status":"duplicate","event_id":"demo-invoice-001"}
```

The operator CLI lists only receipt metadata, not signatures, digests, or payloads. Its output includes the actual Unix receipt time. To prune receipts older than 30 days:

```bash
python -m webhook_inbox.cli prune --days 30
```

Pruning also removes the associated idempotency protection. Choose retention longer than the sender's maximum retry period and do not prune prematurely.

## API contract

| Method and route | Purpose |
| --- | --- |
| `GET /health` | Liveness (does not imply database readiness) |
| `POST /v1/events` | Authenticate and register one receipt |

The POST requires an application/json UTF-8 object with a string `type` (1–100 ASCII letters, digits, dot, underscore, colon or hyphen; first character alphanumeric). Other JSON fields are allowed. Duplicate keys, non-standard NaN/Infinity, malformed JSON, and compressed bodies are rejected.

Required headers (each must appear once):

| Header | Value |
| --- | --- |
| Content-Type | application/json |
| X-Webhook-ID | Globally unique event ID, 1–128 characters using the same allowed alphabet as type |
| X-Webhook-Timestamp | Unix epoch seconds, unsigned decimal without leading zeroes |
| X-Webhook-Signature | `v1=` followed by lowercase hexadecimal HMAC-SHA256 |

Signing input is the following byte concatenation, where the final body segment is the exact UTF-8 bytes sent:

```python
message = b"v1\n" + timestamp.encode("ascii") + b"\n" + event_id.encode("ascii") + b"\n" + body
signature = "v1=" + hmac.new(secret, message, hashlib.sha256).hexdigest()
```

The versioned protocol is custom; it is not a drop-in replacement for Stripe, GitHub, or other providers' signing schemes. On retry, keep the same event ID and exact body bytes; recalculate timestamp and signature. A semantically identical payload with different whitespace is a different byte sequence and therefore a conflict if it reuses an existing ID.

| Status | Meaning |
| --- | --- |
| 201 | New receipt committed |
| 200 | Identical body already registered under the same ID |
| 400 | Missing/duplicated required header or malformed event |
| 401 | Invalid or expired signature |
| 409 | Existing ID with different body bytes |
| 413 | Body exceeds the configured limit |
| 415 | Unsupported media type or encoding |
| 503 | Receipt store unavailable; retry with backoff |

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `WEBHOOK_SECRET_HEX` | Required | Exactly 64 hex characters (32 random bytes); no default |
| `WEBHOOK_DB` | `data/receipts.sqlite3` | Path to SQLite database |
| `WEBHOOK_WINDOW_SECONDS` | 300 | Maximum absolute clock skew (1–3600 s) |
| `WEBHOOK_MAX_BODY_BYTES` | 65536 | Hard streamed-body limit (1–1048576 bytes) |

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

Tests use temporary databases and random test secrets and require no network or third-party services. They exercise API response contracts, body tampering, replay windows, duplicate delivery, conflicting delivery, malformed payloads, limits, restart persistence, concurrent writes, retention, and error sanitization. CI runs the same suite on Python 3.11, 3.12, and 3.13. The dependency files specify compatible ranges rather than a fully pinned transitive lock; a deployment should lock and scan its resolved dependency set.

## Container

With Docker installed, and a valid `WEBHOOK_SECRET_HEX` exported in the current shell:

```bash
docker build -t signed-webhook-inbox .
docker run --rm -p 127.0.0.1:8000:8000 -e WEBHOOK_SECRET_HEX \
  -v webhook-receipts:/data signed-webhook-inbox
```

The container runs as a non-root user and persists receipt metadata in a named volume. Do not expose the container publicly without a TLS reverse proxy and appropriate operational controls.

## Security and operational boundaries

- Use HTTPS across untrusted networks and an ingress proxy with request timeouts, concurrency limits, and rate limiting. The built-in body limit is not a substitute for ingress controls.
- This is a single trust domain with one shared secret. Separate deployments or extend the protocol with authenticated source identities before accepting multiple independent senders.
- A valid signed request replayed within the configured timestamp window receives the idempotent response; an expired signature is rejected. Rotate secrets through your deployment secret manager; this version has no multi-key rotation protocol.
- Metadata and digests can still disclose information about low-entropy or sensitive events. Protect database files, backups, and operator access; avoid sensitive event identifiers and types. Establish a retention policy.
- SQLite is intended for a single host / modest workloads. Do not share its database file across unrelated machines. For distributed scaling, migrate the unique constraint and transaction semantics to a server database.
- No production security certification or performance benchmark is claimed. Deploy only after threat modeling, dependency scanning, and environment-specific validation.

## Layout

```text
webhook_inbox/
  api.py        Request validation and application factory
  security.py   Signing and verification protocol
  store.py      SQLite transaction and retention operations
  cli.py        Local receipt inspection and pruning
tests/         Offline unit and integration tests
examples/      Synthetic sender for local smoke testing
.github/       CI workflow
```

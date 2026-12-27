"""FastAPI webhook receiver with a narrowly scoped public interface."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .security import verify
from .store import ReceiptStore

_EVENT_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}", re.ASCII)


@dataclass(frozen=True)
class Settings:
    secret: bytes = field(repr=False)
    database: Path = Path("data/receipts.sqlite3")
    timestamp_window: int = 300
    max_body_bytes: int = 65_536

    def __post_init__(self):
        if len(self.secret) != 32:
            raise ValueError("A 32-byte signing secret is required")
        if not 1 <= self.timestamp_window <= 3600:
            raise ValueError("Timestamp window must be 1–3600 seconds")
        if not 1 <= self.max_body_bytes <= 1_048_576:
            raise ValueError("Body cap must be 1–1048576 bytes")

    @classmethod
    def from_env(cls):
        raw = os.getenv("WEBHOOK_SECRET_HEX", "")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", raw):
            raise ValueError("Set WEBHOOK_SECRET_HEX to 64 hexadecimal characters")
        return cls(
            secret=bytes.fromhex(raw),
            database=Path(os.getenv("WEBHOOK_DB", "data/receipts.sqlite3")),
            timestamp_window=int(os.getenv("WEBHOOK_WINDOW_SECONDS", "300")),
            max_body_bytes=int(os.getenv("WEBHOOK_MAX_BODY_BYTES", "65536")),
        )


def one_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1:
        raise HTTPException(400, f"Exactly one {name} header is required")
    return values[0]


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError("Non-standard JSON constant")


def event_type_from(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=unique_keys,
                             parse_constant=reject_constant)
        if not isinstance(payload, dict):
            raise ValueError("Expected object")
        event_type = payload.get("type")
        if not isinstance(event_type, str) or not _EVENT_TYPE.fullmatch(event_type):
            raise ValueError("Invalid event type")
        return event_type
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid JSON event") from None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = ReceiptStore(settings.database)

    @asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(store.initialize)
        yield

    app = FastAPI(title="Signed Webhook Inbox", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/v1/events")
    async def receive(request: Request):
        content_type = one_header(request, "content-type")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Content-Type must be application/json")
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise HTTPException(415, "Compressed bodies are not supported")
        timestamp = one_header(request, "x-webhook-timestamp")
        event_id = one_header(request, "x-webhook-id")
        signature = one_header(request, "x-webhook-signature")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > settings.max_body_bytes:
                raise HTTPException(413, "Request body exceeds limit")
            body.extend(chunk)
        raw = bytes(body)
        now = int(time.time())
        if not verify(settings.secret, timestamp, event_id, signature, raw,
                      now=now, window=settings.timestamp_window):
            raise HTTPException(401, "Invalid or expired signature")
        event_type = event_type_from(raw)
        digest = hashlib.sha256(raw).hexdigest()
        try:
            status = await run_in_threadpool(store.register, event_id, event_type, digest, now)
        except sqlite3.Error:
            raise HTTPException(503, "Receipt store unavailable") from None
        if status == "conflict":
            raise HTTPException(409, "Event ID already registered with different content")
        return JSONResponse({"status": status, "event_id": event_id},
                            status_code=201 if status == "accepted" else 200)

    return app

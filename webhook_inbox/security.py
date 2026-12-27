"""Versioned signing protocol for senders and receivers."""

import hashlib
import hmac
import re

EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", re.ASCII)
_TIMESTAMP = re.compile(r"(?:0|[1-9][0-9]{0,11})", re.ASCII)
_SIGNATURE = re.compile(r"v1=[0-9a-f]{64}", re.ASCII)


def sign(secret: bytes, timestamp: str, event_id: str, body: bytes) -> str:
    """Sign the exact request bytes and their metadata (not re-encoded JSON)."""
    message = b"v1\n" + timestamp.encode("ascii") + b"\n" + event_id.encode("ascii") + b"\n" + body
    return "v1=" + hmac.new(secret, message, hashlib.sha256).hexdigest()


def verify(secret: bytes, timestamp: str, event_id: str, signature: str,
           body: bytes, *, now: int, window: int) -> bool:
    if not (_TIMESTAMP.fullmatch(timestamp) and EVENT_ID.fullmatch(event_id)
            and _SIGNATURE.fullmatch(signature)):
        return False
    if abs(now - int(timestamp)) > window:
        return False
    return hmac.compare_digest(sign(secret, timestamp, event_id, body), signature)

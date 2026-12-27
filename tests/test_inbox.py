import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from webhook_inbox.api import Settings, create_app
from webhook_inbox.security import sign, verify
from webhook_inbox.store import ReceiptStore


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.secret = os.urandom(32)
        self.path = Path(self.temp.name) / "inbox.sqlite3"
        self.settings = Settings(self.secret, self.path, max_body_bytes=512)
        self.client = TestClient(create_app(self.settings))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.body = b'{"type":"invoice.paid","private":"not retained"}'

    def headers(self, body=None, event_id="evt-1", timestamp=None):
        body = self.body if body is None else body
        timestamp = str(int(time.time())) if timestamp is None else timestamp
        return {
            "Content-Type": "application/json",
            "X-Webhook-ID": event_id,
            "X-Webhook-Timestamp": timestamp,
            "X-Webhook-Signature": sign(self.secret, timestamp, event_id, body),
        }

    def send(self, body=None, headers=None):
        body = self.body if body is None else body
        return self.client.post("/v1/events", content=body,
                                headers=self.headers(body) if headers is None else headers)

    def test_health(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

    def test_accepted(self):
        result = self.send()
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json(), {"status": "accepted", "event_id": "evt-1"})

    def test_duplicate(self):
        self.send()
        result = self.send()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "duplicate")
        self.assertEqual(len(ReceiptStore(self.path).recent()), 1)

    def test_id_collision(self):
        self.send()
        self.assertEqual(self.send(b'{"type":"invoice.failed"}').status_code, 409)

    def test_stale_signature(self):
        headers = self.headers(timestamp=str(int(time.time()) - 301))
        self.assertEqual(self.send(headers=headers).status_code, 401)

    def test_future_signature(self):
        headers = self.headers(timestamp=str(int(time.time()) + 301))
        self.assertEqual(self.send(headers=headers).status_code, 401)

    def test_tampered_body(self):
        self.assertEqual(self.send(b'{"type":"changed"}', self.headers()).status_code, 401)

    def test_tampered_event_id(self):
        headers = self.headers()
        headers["X-Webhook-ID"] = "evt-2"
        self.assertEqual(self.send(headers=headers).status_code, 401)

    def test_wrong_secret(self):
        headers = self.headers()
        headers["X-Webhook-Signature"] = sign(os.urandom(32), headers["X-Webhook-Timestamp"],
                                            headers["X-Webhook-ID"], self.body)
        self.assertEqual(self.send(headers=headers).status_code, 401)

    def test_missing_header(self):
        headers = self.headers()
        del headers["X-Webhook-Signature"]
        self.assertEqual(self.send(headers=headers).status_code, 400)

    def test_repeated_header(self):
        headers = list(self.headers().items()) + [("x-webhook-id", "evt-2")]
        self.assertEqual(self.send(headers=headers).status_code, 400)

    def test_invalid_id(self):
        self.assertEqual(self.send(headers=self.headers(event_id="bad id")).status_code, 401)

    def test_wrong_content_type(self):
        headers = self.headers()
        headers["Content-Type"] = "text/plain"
        self.assertEqual(self.send(headers=headers).status_code, 415)

    def test_compressed_content(self):
        headers = self.headers()
        headers["Content-Encoding"] = "gzip"
        self.assertEqual(self.send(headers=headers).status_code, 415)

    def test_body_cap(self):
        self.assertEqual(self.send(b"x" * 513).status_code, 413)

    def test_malformed_json(self):
        self.assertEqual(self.send(b"{broken").status_code, 400)

    def test_invalid_utf8(self):
        self.assertEqual(self.send(b"\xff").status_code, 400)

    def test_bad_event_type(self):
        self.assertEqual(self.send(b'{"type":10}').status_code, 400)

    def test_duplicate_json_key(self):
        self.assertEqual(self.send(b'{"type":"a","type":"b"}').status_code, 400)

    def test_nonstandard_json(self):
        self.assertEqual(self.send(b'{"type":"a","x":NaN}').status_code, 400)

    def test_no_payload_persisted(self):
        self.send()
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT * FROM receipts").fetchone()
        self.assertEqual(row[2], hashlib.sha256(self.body).hexdigest())
        self.assertNotIn(b"not retained", self.path.read_bytes())

    def test_no_public_receipt_listing(self):
        self.assertEqual(self.client.get("/v1/events").status_code, 405)

    def test_db_failure_is_generic(self):
        with patch.object(ReceiptStore, "register", side_effect=sqlite3.OperationalError("private path")):
            result = self.send()
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("private path", result.text)

    def test_receipt_survives_app_restart(self):
        self.send()
        with TestClient(create_app(self.settings)) as restarted:
            response = restarted.post("/v1/events", content=self.body, headers=self.headers())
        self.assertEqual(response.json()["status"], "duplicate")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ReceiptStore(Path(self.temp.name) / "receipts.sqlite3")
        self.store.initialize()

    def test_concurrent_retries(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: self.store.register("a", "event", "hash", 100), range(16)))
        self.assertEqual(outcomes.count("accepted"), 1)
        self.assertEqual(outcomes.count("duplicate"), 15)

    def test_concurrent_collision(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda i: self.store.register("a", "event", str(i), 100), range(8)))
        self.assertEqual(outcomes.count("accepted"), 1)
        self.assertEqual(outcomes.count("conflict"), 7)

    def test_prune_before_not_inclusive(self):
        self.store.register("old", "event", "hash", 100)
        self.store.register("new", "event", "hash", 200)
        self.assertEqual(self.store.prune(200), 1)
        self.assertEqual([x["event_id"] for x in self.store.recent()], ["new"])

    def test_signature_boundary(self):
        secret = os.urandom(32)
        signature = sign(secret, "1000", "a", b"{}")
        self.assertTrue(verify(secret, "1000", "a", signature, b"{}", now=1300, window=300))
        self.assertFalse(verify(secret, "1000", "a", signature, b"{}", now=1301, window=300))

    def test_missing_secret_fails_closed(self):
        with patch.dict(os.environ, {"WEBHOOK_SECRET_HEX": ""}):
            with self.assertRaises(ValueError):
                Settings.from_env()

    def test_secret_not_in_repr(self):
        self.assertNotIn(repr(b"x" * 32), repr(Settings(b"x" * 32)))


if __name__ == "__main__":
    unittest.main()

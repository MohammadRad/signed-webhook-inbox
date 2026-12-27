"""Send a synthetic event to the local webhook receiver."""

import argparse
import json
import os
import time
from urllib.request import Request, urlopen

from webhook_inbox.security import sign


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-id", default="demo-invoice-001")
    args = parser.parse_args()
    secret = bytes.fromhex(os.environ["WEBHOOK_SECRET_HEX"])
    payload = json.dumps({"type": "invoice.paid", "invoice_id": "demo-001"},
                         separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    request = Request(
        "http://127.0.0.1:8000/v1/events",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Webhook-ID": args.event_id,
            "X-Webhook-Timestamp": timestamp,
            "X-Webhook-Signature": sign(secret, timestamp, args.event_id, payload),
        },
        method="POST",
    )
    with urlopen(request, timeout=5) as response:
        print(response.status, response.read().decode())


if __name__ == "__main__":
    main()

"""Local operator interface; intentionally not exposed over HTTP."""

import argparse
import json
import os
from pathlib import Path
import time

from .store import ReceiptStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.getenv("WEBHOOK_DB", "data/receipts.sqlite3")))
    sub = parser.add_subparsers(dest="command", required=True)
    recent = sub.add_parser("recent", help="List recent receipt metadata")
    recent.add_argument("--limit", type=int, default=20)
    prune = sub.add_parser("prune", help="Delete receipts older than a retention threshold")
    prune.add_argument("--days", type=int, required=True)
    args = parser.parse_args()
    store = ReceiptStore(args.db)
    if args.command == "recent":
        if not 1 <= args.limit <= 1000:
            parser.error("--limit must be between 1 and 1000")
        store.initialize()
        result = store.recent(args.limit)
    else:
        if args.days < 1:
            parser.error("--days must be at least 1")
        store.initialize()
        result = {"deleted": store.prune(int(time.time()) - args.days * 86400)}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

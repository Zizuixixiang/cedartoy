#!/usr/bin/env python3
"""Close inactive feedback tickets without importing the server or migrating data."""
import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cedar_backend.feedback_tickets import close_expired


def cleanup(db_path):
    """Require an existing account DB; serialize with replies and other writers."""
    path = Path(db_path)
    if not path.is_absolute():
        raise ValueError("account database path must be absolute")
    # mode=rw refuses to create a database if the deployment path is wrong.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=30)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # Fail closed on a sessions/legacy database. Never initialize its schema.
        conn.execute("SELECT id FROM toy_users LIMIT 0")
        return close_expired(conn, int(time.time()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("TURTLE_SOUP_DB"),
                        help="absolute account DB path (default: TURTLE_SOUP_DB; required)")
    args = parser.parse_args(argv)
    if not args.db:
        parser.error("set TURTLE_SOUP_DB or pass --db; no implicit production default")
    try:
        count = cleanup(args.db)
    except (sqlite3.Error, ValueError) as exc:
        print(f"feedback cleanup failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"closed": count}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

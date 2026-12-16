"""Apply the reviewed Turtle Soup text edits after taking a private SQLite snapshot.

Pass the running turtle-soup service's verified DB path and a new backup filename.
Offsets in the JSON patch count Unicode characters after all preceding edits to
that row. Both hashes cover [title, surface, answer] as compact UTF-8 JSON.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3


PATCH = Path(__file__).with_name("turtle_puzzle_review_patch.json")
TEXT_FIELDS = ("surface", "answer")


def fingerprint(title, surface, answer):
    encoded = json.dumps([title, surface, answer], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def pending_changes(db, patch):
    changes = []
    seen = set()
    for item in patch:
        pid = item["id"]
        if pid in seen or pid in (68, 72):
            raise ValueError(f"Unexpected duplicate or protected puzzle ID {pid}")
        seen.add(pid)
        row = db.execute(
            "SELECT title, surface, answer, enabled FROM puzzles WHERE id = ?", (pid,)
        ).fetchone()
        if row is None or row[0] != item["title"] or row[3] != 1:
            raise ValueError(f"Unexpected puzzle identity or enabled state for ID {pid}")
        digest = fingerprint(*row[:3])
        if digest == item["after_sha256"]:
            continue
        if digest != item["before_sha256"]:
            raise ValueError(f"Source text changed for puzzle {pid}")
        original = dict(zip(TEXT_FIELDS, row[1:3]))
        updated = original.copy()
        for edit in item["edits"]:
            field, offset = edit["field"], edit["offset"]
            if field not in TEXT_FIELDS:
                raise ValueError(f"Unexpected column for puzzle {pid}: {field}")
            value = updated[field]
            before = edit["old"]
            if not 0 <= offset <= len(value) or not value.startswith(before, offset):
                raise ValueError(f"Patch text mismatch for puzzle {pid}, {field} at {offset}")
            updated[field] = value[:offset] + edit["new"] + value[offset + len(before):]
        if fingerprint(row[0], updated["surface"], updated["answer"]) != item["after_sha256"]:
            raise ValueError(f"Result hash mismatch for puzzle {pid}")
        changes.append((pid, {f: updated[f] for f in TEXT_FIELDS if updated[f] != original[f]}))
    return changes


def private_snapshot(source_uri, destination):
    # Never reuse an old backup or create a world-readable copy of the account DB.
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        with closing(sqlite3.connect(source_uri + "?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(destination)) as backup:
                reader.execute("PRAGMA query_only=ON")
                reader.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Backup failed the SQLite integrity check")
    except BaseException:
        destination.unlink()
        raise


def authorize_text_update(action, table, column, database, trigger):
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if (action == sqlite3.SQLITE_UPDATE and database == "main" and table == "puzzles"
                and column in TEXT_FIELDS and trigger is None):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def migrate(db_path, backup_path, patch_path=None):
    source = Path(db_path).resolve(strict=True)
    backup = Path(backup_path).absolute()
    if str(backup.resolve()) in {str(source) + ext for ext in ("", "-wal", "-shm", "-journal")}:
        raise ValueError("Backup must be separate from the source database and its sidecars")
    manifest = PATCH if patch_path is None else Path(patch_path)
    patch = json.loads(manifest.read_text(encoding="utf-8"))
    uri = source.as_uri()
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        changes = pending_changes(db, patch)
        if not changes:
            return []
        # The writer reservation holds the validated preimage steady while a
        # separate read connection snapshots the last committed database.
        private_snapshot(uri, backup)
        db.set_authorizer(authorize_text_update)
        for pid, fields in changes:
            assignments = ", ".join(f"{field} = ?" for field in fields)
            db.execute(f"UPDATE puzzles SET {assignments} WHERE id = ?", (*fields.values(), pid))
        if pending_changes(db, patch):
            raise ValueError("Stored puzzle text did not match the verified patch")
    return [pid for pid, _ in changes]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--backup", required=True, type=Path, help="New SQLite snapshot path")
    parser.add_argument("--patch", type=Path, default=PATCH, help="Reviewed JSON patch to apply")
    args = parser.parse_args()
    changed = migrate(args.db, args.backup, args.patch)
    if changed:
        print(f"Updated {len(changed)} puzzles. Backup: {args.backup}")
    else:
        print("All reviewed puzzle texts already match.")


if __name__ == "__main__":
    main()

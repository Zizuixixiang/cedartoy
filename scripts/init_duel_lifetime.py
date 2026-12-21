"""Install/reconcile the admin-only Duel lifetime counters on an explicit DB.

Run from the repository root: python3 -m scripts.init_duel_lifetime --db PATH
"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from vendor.duel.app.desktop_demo import DEMO_ROOMS, KWX_DEMO_ROOM


# These operator-seeded IDs contain 0, outside _new_room_id's alphabet. Using
# the seed registry also works before seats are inserted and after room cleanup.
DEMO_IDS = ", ".join("'" + rid.replace("'", "''") + "'"
                     for rid in (*DEMO_ROOMS.values(), KWX_DEMO_ROOM))


def _state(prefix):
    return f"""CASE
        WHEN {prefix}status IN ('finished', 'archived') THEN {prefix}status
        WHEN {prefix}status = 'playing' AND {prefix}revision > 0 THEN 'playing'
    END"""


def _install(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS admin_duel_records (
        room_id TEXT PRIMARY KEY, state TEXT NOT NULL
            CHECK (state IN ('playing', 'finished', 'archived')),
        authority INTEGER NOT NULL CHECK (authority BETWEEN 1 AND 4)
    ) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS admin_duel_counts (
        state TEXT PRIMARY KEY CHECK (state IN ('playing', 'finished', 'archived')),
        rooms INTEGER NOT NULL CHECK (rooms >= 0)
    ) WITHOUT ROWID""")
    # Reconcile the derived counts on reinstall, keeping durable room records.
    for state in ("playing", "finished", "archived"):
        conn.execute("""INSERT INTO admin_duel_counts
            SELECT ?, COUNT(*) FROM admin_duel_records WHERE state = ?
            ON CONFLICT(state) DO UPDATE SET rooms = excluded.rooms""", (state, state))

    for name, event, body in (
        ("add", "AFTER INSERT", "UPDATE admin_duel_counts SET rooms = rooms + 1 WHERE state = NEW.state;"),
        ("remove", "AFTER DELETE", "UPDATE admin_duel_counts SET rooms = rooms - 1 WHERE state = OLD.state;"),
        ("move", "AFTER UPDATE OF state",
         """UPDATE admin_duel_counts SET rooms = rooms - 1 WHERE state = OLD.state;
            UPDATE admin_duel_counts SET rooms = rooms + 1 WHERE state = NEW.state;"""),
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS admin_duel_count_{name}")
        changed = "WHEN OLD.state <> NEW.state" if name == "move" else ""
        conn.execute(f"""CREATE TRIGGER admin_duel_count_{name} {event} ON admin_duel_records {changed}
            BEGIN {body} END""")

    new = _state("NEW.")
    upsert = """ON CONFLICT(room_id) DO UPDATE SET state = excluded.state, authority = 4
                WHERE state <> excluded.state OR authority <> 4"""
    for name, event, condition in (
        ("insert", "INSERT", ""),
        ("update", "UPDATE OF status, revision", f"({new}) IS NOT ({_state('OLD.')}) AND"),
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS admin_duel_room_{name}")
        conn.execute(f"""CREATE TRIGGER admin_duel_room_{name} AFTER {event} ON rooms
            WHEN {condition} NEW.room_id NOT IN ({DEMO_IDS})
            BEGIN
                DELETE FROM admin_duel_records WHERE room_id = NEW.room_id AND ({new}) IS NULL;
                INSERT INTO admin_duel_records SELECT NEW.room_id, {new}, 4
                WHERE ({new}) IS NOT NULL {upsert};
            END""")

    state = _state("r.")
    conn.execute(f"""DELETE FROM admin_duel_records WHERE room_id IN ({DEMO_IDS})
        OR room_id IN (SELECT r.room_id FROM rooms r WHERE ({state}) IS NULL)""")
    conn.execute(f"""INSERT INTO admin_duel_records
        SELECT r.room_id, {state}, 4 FROM rooms r
        WHERE ({state}) IS NOT NULL AND r.room_id NOT IN ({DEMO_IDS}) {upsert}""")

    # In descending evidence order. Even an unstarted live room vetoes history.
    sources = [
        (3, """SELECT room_id, CASE terminal_reason WHEN 'stale_archive' THEN 'archived'
               ELSE 'finished' END AS state FROM achievement_matches"""),
        (2, """SELECT reference_id AS room_id,
               CASE WHEN MAX(event_type = 'finished' AND summary LIKE '%房间已结束')
                    THEN 'archived' ELSE 'finished' END AS state
           FROM notifications WHERE category = 'game' AND (
               (event_type = 'finished' AND (summary LIKE '%房间已结束' OR summary LIKE '%对局已结束'))
               OR event_type = 'resigned'
               OR (event_type = 'left' AND summary LIKE '%弃权离开%对局'))
           GROUP BY reference_id"""),
        (1, """SELECT reference_id AS room_id, 'finished' AS state FROM chip_settlement_batches
           WHERE reference_type = 'duel_room'"""),
        (1, """SELECT reference_id AS room_id, 'finished' AS state FROM chip_ledger
           WHERE reference_type = 'duel_room' AND transaction_type IN ('duel_win', 'duel_loss')"""),
    ]
    for authority, source in sources:
        conn.execute(f"""INSERT INTO admin_duel_records
            SELECT h.room_id, h.state, ? FROM ({source}) h
            WHERE h.room_id <> '' AND h.room_id NOT IN ({DEMO_IDS})
              AND NOT EXISTS (SELECT 1 FROM rooms r WHERE r.room_id = h.room_id)
            ON CONFLICT(room_id) DO UPDATE SET state = excluded.state, authority = excluded.authority
            WHERE state = 'playing' OR authority < excluded.authority
               OR (authority = excluded.authority AND state = 'finished' AND excluded.state = 'archived')
        """, (authority,))


def initialize(path):
    uri = Path(path).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn, conn:
        # The writer lock covers DDL, the evidence snapshot and counter updates.
        conn.execute("BEGIN IMMEDIATE")
        _install(conn)
        return dict(conn.execute("SELECT state, rooms FROM admin_duel_counts"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    counts = initialize(parser.parse_args().db)
    print(f"累计 {sum(counts.values())}，已结束 {counts['finished']}，"
          f"已归档 {counts['archived']}，进行中 {counts['playing']}")

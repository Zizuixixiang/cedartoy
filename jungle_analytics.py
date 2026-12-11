"""Anonymous Jungle commit statistics. Store in the configured sessions DB.

Open capture() around an authenticated play call. Under the save lock, pass
the validated after-state to observe_commit() once, immediately after replace.
Outside the lock call capture's record(response) once. An exception or a replay
that did not execute a new commit leaves nothing to record.

Each death samples game hours since the initial 08:00 on that save's timeline.
Recover rewinds to the checkpoint. Later deaths are additional observations,
including repeated game time, never distinct people or a mortality rate.
"""
import contextlib
import contextvars
import logging
from pathlib import Path
import sqlite3
import sys
import time

from game_activity import RETENTION_SECONDS, response_succeeded

logger = logging.getLogger(__name__)
WINDOWS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "14d": 14 * 86400, "30d": 30 * 86400}
MODES = ("tourist", "walk", "welcome", "king", "green_hell", "custom")
CAUSES = ("direct_damage", "snake_venom", "spider_venom", "scorpion_venom", "venom",
          "dehydration", "bleeding", "infection", "nutrition_depletion", "multiple", "unknown")
SIDECAR = ".jungle-death-cause"
_current = contextvars.ContextVar("jungle_commit_capture", default=None)


def _warn(stage, exc):
    # Exception text can contain a save path, private input or an account ID.
    logger.warning("Jungle telemetry %s failed (%s, code=%s)", stage, type(exc).__name__,
                   getattr(exc, "sqlite_errorname", None) or getattr(exc, "errno", None))


def _death_cause(work_dir):
    try:
        with (Path(work_dir) / SIDECAR).open("rb") as stream:
            reason = stream.read(32).decode("ascii")
        if reason not in CAUSES:
            raise ValueError("invalid cause")
        return reason
    except (OSError, TypeError, ValueError) as exc:
        _warn("death sidecar", exc)
        return "unknown"


class _Capture:
    def __init__(self, db_path):
        self.db_path = db_path
        self.event = None

    def record(self, response):
        """Consume the captured commit after the game lock is released."""
        event, self.event = self.event, None
        if event is None:
            return
        try:
            if response_succeeded(response):
                _insert(self.db_path, event)
        except Exception as exc:
            _warn("event write", exc)


@contextlib.contextmanager
def capture(db_path):
    """One synchronous play call. Pass None for guests or disabled collection."""
    request = _Capture(db_path)
    token = _current.set(request if db_path is not None else None)
    try:
        yield request
    finally:
        _current.reset(token)
        request.event = None


def collecting():
    """Only opt the private CLI subprocess into the sidecar when collecting."""
    return _current.get() is not None


def observe_commit(action, before_dead, after, work_dir):
    """Trusted canonical engine action, old dead flag (None if absent), validated new save."""
    request = _current.get()
    if request is None or action in ("import", "export"):
        return
    try:
        dead = after["dead"]
        if action == "new" and dead is False:
            kind = "new"
        elif action == "recover" and before_dead is True and dead is False:
            kind = "recover"
        elif action not in ("new", "recover") and before_dead is False and dead is True:
            kind = "death"
        else:
            return
        mode = after.get("difficulty", "welcome")  # Engine default for legacy saves.
        if mode not in MODES:
            raise ValueError("invalid mode")
        turn = after["turn"]
        if type(turn) is not int or not 0 <= turn <= 2**63 - 1:
            _warn("turn sample", ValueError())
            turn = None
        hours = cause = None
        if kind == "death":
            cause = _death_cause(work_dir)
            clock = after["time"]
            if type(clock) in (int, float) and 8 <= clock <= sys.float_info.max:
                hours = clock - 8.0
            else:
                _warn("duration sample", ValueError())
        request.event = (time.time(), mode, kind, turn, hours, cause)
    except Exception as exc:
        _warn("commit observation", exc)


def _connect(path, mode):
    # Reads never create a database. The first authenticated commit can initialize a fresh sessions DB.
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=" + mode, uri=True,
                           timeout=2.0 if mode == "ro" else 0.2)


def _init(conn):
    # Only code-owned tuples are interpolated. No free text columns.
    conn.execute(f"""CREATE TABLE IF NOT EXISTS jungle_lifecycle_events (
        occurred_at REAL NOT NULL,
        difficulty TEXT NOT NULL CHECK(difficulty IN {MODES}),
        event TEXT NOT NULL CHECK(event IN ('new','death','recover')),
        turn INTEGER CHECK(typeof(turn) = 'integer' AND turn >= 0 OR turn IS NULL),
        survival_hours REAL CHECK(typeof(survival_hours) = 'real' AND survival_hours >= 0
                                  OR survival_hours IS NULL),
        cause TEXT CHECK(cause IN {CAUSES}),
        CHECK((event = 'death' AND cause IS NOT NULL) OR
              (event != 'death' AND cause IS NULL AND survival_hours IS NULL))
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_jungle_lifecycle_time
                    ON jungle_lifecycle_events(occurred_at)""")


def _prune(conn, now):
    return conn.execute("DELETE FROM jungle_lifecycle_events WHERE occurred_at < ?",
                        (now - RETENTION_SECONDS,)).rowcount


def _insert(path, event):
    with contextlib.closing(_connect(path, "rwc")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        _init(conn)
        conn.execute("""INSERT INTO jungle_lifecycle_events
                        (occurred_at, difficulty, event, turn, survival_hours, cause)
                        VALUES (?, ?, ?, ?, ?, ?)""", event)
        _prune(conn, time.time())


def _table_exists(conn):
    return conn.execute("""SELECT 1 FROM sqlite_master
                           WHERE type='table' AND name='jungle_lifecycle_events'""").fetchone() is not None


def prune(db_path):
    """Daily maintenance for idle games. Returns rows removed, propagates DB errors."""
    with contextlib.closing(_connect(db_path, "rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return _prune(conn, time.time()) if _table_exists(conn) else 0


def aggregate(db_path, period, *, now=None):
    """Count committed lifecycle transitions within the selected UTC interval."""
    if period not in WINDOWS:
        raise ValueError("unsupported Jungle statistics window")
    now = time.time() if now is None else now
    counts = {"new": 0, "death": 0, "recover": 0}
    result = {**counts, "avg_survival_hours": None, "death_causes": dict.fromkeys(CAUSES, 0),
              "by_difficulty": {mode: counts.copy() for mode in MODES}}
    hours = samples = 0
    with contextlib.closing(_connect(db_path, "ro")) as conn:
        if _table_exists(conn):
            for mode, kind, cause, n, duration, valid in conn.execute("""
                SELECT difficulty, event, cause, COUNT(*), SUM(survival_hours), COUNT(survival_hours)
                FROM jungle_lifecycle_events WHERE occurred_at >= ? AND occurred_at < ?
                GROUP BY difficulty, event, cause
            """, (now - WINDOWS[period], now)):
                result[kind] += n
                result["by_difficulty"][mode][kind] += n
                if kind == "death":
                    result["death_causes"][cause] += n
                    hours += duration or 0
                    samples += valid
    if samples:
        result["avg_survival_hours"] = hours / samples
    return result

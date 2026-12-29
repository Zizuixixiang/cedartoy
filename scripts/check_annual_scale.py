"""Opt-in Linux rehearsal: python3 -m scripts.check_annual_scale. Synthetic data only."""
from contextlib import closing
from datetime import date
import json
from multiprocessing import get_context
import os
from pathlib import Path
import resource
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import game_activity
from cedar_backend import operations_statistics as stats
from scripts import annual_reports as job

N = 16_000
END = stats.midnight(date(2027, 1, 1))
START = END - 96 * stats.DAY + 18103


def prepare(root):
    key = os.urandom(32)
    (root/"key").write_bytes(key)
    (root/"key").chmod(0o600)
    with closing(sqlite3.connect(root/"accounts")) as db, db:
        db.executescript("""
            CREATE TABLE toy_users(id INTEGER PRIMARY KEY,is_ai,username,created_at,deleted_at,
                                   avatar_type,avatar_value,deletion_requested_at_epoch);
            CREATE TABLE user_bindings(id INTEGER PRIMARY KEY,human_user_id,ai_user_id);
            CREATE TABLE players(id INTEGER PRIMARY KEY,user_id,is_guest,is_ai,ask_count,game_count,win_count);
            CREATE TABLE rooms(winner_id,status,finished_at);
            CREATE TABLE game_logs(player_id,type,created_at);
        """)
        db.executemany("""INSERT INTO toy_users VALUES(?,?,?,'2026-01-01 00:00:00',NULL,'emoji','🐻',NULL)""",
                       ((i, i % 2, "合成账号"+str(i)) for i in range(1, N+1)))
        db.executescript("""
            INSERT INTO user_bindings SELECT id,id,id-1 FROM toy_users WHERE is_ai=0;
            INSERT INTO players SELECT id+20000,id,0,is_ai,133,7,1 FROM toy_users;
            INSERT INTO rooms SELECT id,'finished','2026-12-17 12:00:00' FROM players;
        """)
    with closing(sqlite3.connect(root/"duel")) as db, db:
        db.executescript("""
            CREATE TABLE rooms(room_id TEXT PRIMARY KEY,status,terminal_reason,terminal_at,winner_player_id,result_json,game_type);
            CREATE TABLE room_participants(room_id,player_id TEXT,role,participant_kind,join_status,
                                            PRIMARY KEY(room_id,player_id));
        """)
        for i in range(2, N+1, 2):
            room = "R"+str(i).replace("0","A")
            db.execute("INSERT INTO rooms VALUES(?,'finished','game_result','2026-12-17T03:00:00Z',?,'{}','gomoku')",
                       (room, str(i)))
            db.executemany("INSERT INTO room_participants VALUES(?,?,?,?,'joined')",
                           [(room,str(i),"human","human"),(room,str(i-1),"ai","bound_machine")])
    with closing(sqlite3.connect(root/"sessions")) as db, db:
        game_activity.init_db(db)
        db.executescript("""
            CREATE TABLE test_results(player_id,game,completed_at);
            CREATE TABLE eco_sessions(player_id TEXT PRIMARY KEY,user_id,save_data,last_active);
        """)
        db.executemany("INSERT INTO test_results VALUES(?,'mbti',?)", ((str(i), START) for i in range(1, N+1)))
        db.executemany("""INSERT INTO eco_sessions VALUES(?,?,'{"turn":78}','2026-12-31 15:00:00')""",
                       ((str(i), i) for i in range(1, N, 2)))
        for i in range(1, N, 16):
            path = root/"saves/garden_cat"/str(i)/"state.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"encyclopedia":[1,2,3]}')
            os.utime(path,(END-2,END-2))
        # 96 actions per account. Rotate the game order, cover both sides of the last watermark.
        games = ("garden_cat","eco","duel","turtle_soup")
        for day in range(96):
            stamp = END-1 if day==95 else START+day*stats.DAY
            db.executemany("INSERT INTO game_activity_events VALUES(?,?,?,?,'play')",
                           ((stamp,games[(i+day//3)%4],str(i),"ai" if i%2 else "human") for i in range(1,N+1)))
    with closing(sqlite3.connect(root/"statistics")) as db, closing(stats.read_only(root/"sessions")) as src:
        # Only the disposable prehistory builder skips fsync. All measured
        # transactions below use SQLite defaults, including the final collection.
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA journal_mode=MEMORY")
        db.execute("PRAGMA cache_size=-32768")
        with db:
            stats.initialize(db, key)
        stats.append_activity(db, src, START, END-60, "fixture", key, minute_since=END)


def archive(root):
    durations = []
    connect = sqlite3.connect

    class TimedConnection(sqlite3.Connection):
        def execute(self, statement, *args):
            result = super().execute(statement, *args)
            if statement == "BEGIN IMMEDIATE":
                self.started = perf_counter()
            return result

        def __exit__(self, *args):
            result = super().__exit__(*args)
            if hasattr(self, "started"):
                durations.append(round((perf_counter()-self.started)*1000, 1))
                del self.started
            return result

    def timed_connect(*args, **kwargs):
        if str(args[0]).endswith("?mode=rw"):
            kwargs["factory"] = TimedConnection
        return connect(*args, **kwargs)

    def run(now):
        return job.generate(root/"accounts", root/"sessions", root/"statistics", root/"key", 2026,
                            now=now, duel=root/"duel")

    with patch.object(job.annual_records.base, "SAVE_ROOT", root/"saves"), patch.object(sqlite3, "connect", timed_connect):
        begin = perf_counter()
        assert run(END) == "等待统计覆盖至年末"
        frozen = perf_counter()
        with closing(connect(root/"statistics")) as db, closing(stats.read_only(root/"sessions")) as src:
            stats.append_activity(db, src, END-60, END+60, "fixture", (root/"key").read_bytes(), minute_since=END)
        caught_up = perf_counter()
        assert run(END+360) == "归档完成"
        published = perf_counter()
        assert run(END+400) == "已归档"
    with closing(stats.read_only(root/"accounts")) as db:
        counts = db.execute("""SELECT count(*),count(report),sum(is_ai),
            count(DISTINCT json_extract(profile,'$.rank')),
            sum(json_extract(report,'$.active_days')=96 AND json_extract(report,'$.game_count')=5
                AND json_array_length(report,'$.months')=4 AND json_extract(report,'$.peak_month')=10
                AND json_extract(report,'$.months[1].active_days')=31
                AND json_extract(report,'$.active_streak')=96 AND json_extract(report,'$.moment') LIKE '9 月 27 日清晨 5 点%'
                AND json_extract(report,'$.highlights.soup.asks')=133
                AND json_extract(report,'$.highlights.duel.finished')=1
                AND json_extract(report,'$.highlights.mind.completed')=1)
            FROM annual_reports WHERE year=2026""").fetchone()
        assert counts == (N,N,N//2,N,N), counts
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT published FROM annual_years WHERE year=2026").fetchone() == (1,)
    print(json.dumps(dict(roster=counts[0], published=counts[1], ai=counts[2], ranks=counts[3],
                          verified_days_and_games=counts[4], write_ms=durations,
                          freeze_s=round(frozen-begin,3), catch_up_s=round(caught_up-frozen,3),
                          publish_s=round(published-caught_up,3), total_s=round(published-begin,3),
                          peak_MiB=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1))))


if __name__ == "__main__":
    with TemporaryDirectory(prefix="annual-scale-") as tmp:
        started = perf_counter()
        prepare(Path(tmp))
        print(f"Prepared {N*96} synthetic events and initial buckets in {perf_counter()-started:.2f}s", flush=True)
        # Fresh interpreter so peak RSS excludes fixture construction and historical ingestion.
        process = get_context("spawn").Process(target=archive, args=(Path(tmp),))
        process.start()
        process.join()
        raise SystemExit(process.exitcode)

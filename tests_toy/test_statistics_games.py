from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cedar_backend import statistics_games as stats
from eco_adapter import handler


class GameStatisticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = {g: Path(tmp.name)/(g+".db") for g in stats.SOURCES}
        self.store = sqlite3.connect(":memory:")
        self.addCleanup(self.store.close)
        self.now = int(time.time())
        self.lo = self.now-3*86400
        self.hi = self.now+3600

    def db(self, game):
        c = sqlite3.connect(self.paths[game])
        self.addCleanup(c.close)
        return c

    def collect(self):
        stats.collect(self.store,soup_path=self.paths["turtle_soup"],sessions_path=self.paths["eco"],
                      duel_path=self.paths["duel"])
        self.store.commit()

    def metrics(self, game, lo=None, hi=None):
        return {r["label"]:r["value"] for r in stats.report(self.store,lo or self.lo,hi or self.hi,game)}

    def test_duel_room_transitions_cross_table_and_peak(self):
        db = self.db("duel")
        db.executescript("""
            CREATE TABLE rooms(room_id TEXT PRIMARY KEY,status,revision,terminal_reason,terminal_at);
            CREATE TABLE room_invites(room_id TEXT PRIMARY KEY);
            CREATE TABLE achievement_matches(room_id TEXT PRIMARY KEY,terminal_at,terminal_reason);
            CREATE TABLE notifications(category,event_type,summary,reference_id,created_at);
            CREATE TABLE admin_duel_records(room_id TEXT PRIMARY KEY,state);
            INSERT INTO admin_duel_records VALUES ('gone','finished'),('no_date','archived');
            INSERT INTO achievement_matches VALUES ('gone',datetime('now'), 'resignation');
            INSERT INTO rooms VALUES ('first','playing',1,NULL,NULL);
        """)
        for _ in range(2):
            with db:
                stats.install(db,"duel")
        with db:
            db.execute("INSERT INTO rooms VALUES ('invite','waiting',0,NULL,NULL)")
            db.execute("INSERT INTO room_invites VALUES ('invite')")
            db.execute("UPDATE rooms SET status='playing',revision=2 WHERE room_id='invite'")
            db.execute("UPDATE rooms SET revision=4 WHERE room_id='invite'")
            db.execute("""UPDATE rooms SET status='finished',terminal_reason='participant_left',
                terminal_at=datetime('now') WHERE room_id='invite'""")
            db.execute("""UPDATE rooms SET status='finished',terminal_reason='game_result',
                terminal_at=datetime('now') WHERE room_id='first'""")
            db.execute("INSERT INTO rooms VALUES ('unstarted','waiting',0,NULL,NULL)")
            db.execute("""UPDATE rooms SET status='archived',terminal_reason='stale_archive',
                terminal_at=datetime('now') WHERE room_id='unstarted'""")
            db.execute("DELETE FROM rooms")
        for _ in range(2):
            self.collect()
            rows = self.metrics("duel")
            self.assertEqual(rows["最高同时活跃房数"],2)
            self.assertEqual(rows["期末进行中"],0)
            self.assertEqual(rows["期末未开局"],0)
            self.assertEqual(rows["普通房 · 正常完赛"],1)
            self.assertEqual(rows["邀请房 · 弃权"],1)
            self.assertEqual(rows["普通房 · 认输"],1)
            self.assertEqual(rows["已结束合计"],3)
            self.assertEqual(rows["终局时间未知"],1)
            self.assertEqual(rows["超时归档"],1)
            self.assertEqual(rows["其中未开局"],1)
            all_rows = {r["label"]:r["value"] for r in stats.report(self.store,0,self.hi,"duel")}
            self.assertEqual(all_rows["超时归档"],2)
            self.assertEqual(all_rows["其中开局状态未知"],1)

    def test_soup_terminal_and_logical_judges_survive_cleanup(self):
        db = self.db("turtle_soup")
        db.execute("CREATE TABLE rooms(id PRIMARY KEY,status,winner_id,finished_at,created_at)")
        with db:
            stats.install(db,"turtle_soup")
        with db:
            db.executemany("INSERT INTO rooms VALUES (?,'playing',NULL,NULL,NULL)",[(1,),(2,)])
            db.execute("UPDATE rooms SET status='finished',winner_id=1 WHERE id=1")
            db.execute("UPDATE rooms SET status='finished' WHERE id=2")
            db.execute("UPDATE rooms SET status='finished'")
            db.execute("DELETE FROM rooms")
        for ok,ms in [(True,900),(True,100),(False,500)]:
            stats.judge_sample(self.paths["turtle_soup"],ok,ms)
        self.collect()
        self.collect()
        rows = self.metrics("turtle_soup")
        for key,val in {"开局":2,"通关":1,"通关率":"50.0%","AI 判题次数":3,
                        "最终服务失败率":"33.3%","平均判题耗时":"500 ms"}.items():
            self.assertEqual(rows[key],val)

    def test_concurrent_terminal_writers_and_rollback(self):
        db = self.db("turtle_soup")
        db.execute("CREATE TABLE rooms(id PRIMARY KEY,status,winner_id,finished_at,created_at)")
        with db:
            stats.install(db, "turtle_soup")
            db.execute("INSERT INTO rooms VALUES (1,'playing',NULL,NULL,NULL)")
        with self.assertRaises(RuntimeError), db:
            db.execute("UPDATE rooms SET status='finished',winner_id=1")
            raise RuntimeError("rollback source transaction")

        def finish(_):
            with closing(sqlite3.connect(self.paths["turtle_soup"])) as writer, writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE rooms SET status='finished',winner_id=1 WHERE status='playing'")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(finish, range(8)))
        self.collect()
        rows = self.metrics("turtle_soup")
        self.assertEqual(rows["开局"], 1)
        self.assertEqual(rows["通关"], 1)
        self.assertEqual(rows["通关率"], "100.0%")

    def test_eco_cohort_midnight_cleanup_and_source_unavailable(self):
        db = self.db("eco")
        db.execute("CREATE TABLE eco_sessions(player_id TEXT PRIMARY KEY, save_data)")
        yesterday = self.now-86400
        with db:
            stats.install(db,"eco")
            db.execute("INSERT INTO eco_sessions VALUES ('a','{}')")
            stats.eco_change(db,'a',yesterday,new=True)
            stats.eco_change(db,'a',self.now,assist=True)
            stats.eco_change(db,'a',self.now,days=2,active=True)
            stats.eco_change(db,'a',self.now,new=True)
            stats.eco_change(db,'a',self.now,imported=True)
            stats.eco_change(db,'a',self.now,assist=True)
            db.execute("DELETE FROM eco_sessions")
        self.collect()
        rows = self.metrics("eco")
        self.assertEqual(rows["新建池塘"],2)
        self.assertEqual(rows["跨自然日持续游玩率"],"50.0%")
        self.assertEqual(rows["人机救灾协作池塘占比"],"50.0%")
        self.assertEqual(rows["模拟推进天数"],2)
        self.assertIsNone(self.metrics("turtle_soup")["专属统计"])
        self.assertIsNone(self.metrics("eco",self.now-5*86400,self.now-4*86400)["新建池塘"])

    def test_pause_restore_and_source_failure_keep_aggregate(self):
        db = self.db("eco")
        db.execute("CREATE TABLE eco_sessions(player_id TEXT PRIMARY KEY, save_data)")
        early = self.now - 7200
        middle = self.now - 5400
        late = self.now - 3600
        with patch.object(stats.time, "time", return_value=early), db:
            stats.install(db, "eco")
            stats.eco_change(db, "a", early, new=True)
        with patch.object(stats.time, "time", return_value=middle), db:
            stats.disable(db, "eco")
        with patch.object(stats.time, "time", return_value=middle), db:
            stats.disable(db, "eco")
            stats.eco_change(db, "b", middle, new=True)
        self.collect()
        self.assertIsNone(self.metrics("eco", middle+60, late)["新建池塘"])
        with patch.object(stats.time, "time", return_value=late), db:
            stats.install(db, "eco")
            stats.eco_change(db, "a", late, assist=True)
            stats.eco_change(db, "b", late, new=True)
        self.collect()
        rows = self.metrics("eco")
        self.assertIn("采集空窗", rows)
        self.assertEqual(rows["新建池塘"], 2)
        self.assertEqual(rows["人机救灾协作池塘占比"], "0.0%")
        with db:
            db.execute("DROP TRIGGER stat_game_eco_delete")
        self.collect()
        self.assertIn("同步状态", self.metrics("eco"))
        self.assertEqual(self.metrics("eco")["新建池塘"], 2)

    def test_real_eco_commands_exclude_confirmation_import_and_interrupted_wait(self):
        with patch.object(handler,'DB_PATH',self.paths["eco"]), patch.object(handler.capacity_alerts,'dispatch_alert'):
            db = self.db("eco")
            handler._init_db(db)
            with db:
                stats.install(db,"eco")
            p = {"player_id":"guest:stattest","seed":8}
            handler.eco_new(p)
            handler.eco_new(p)  # confirmation, no write
            handler.eco_new(dict(p,confirm=True))
            handler._run_player_command(p["player_id"],"new 100;status")
            handler._run_player_command(p["player_id"],"wait 7")
            turn = db.execute("SELECT json_extract(save_data,'$.turn') FROM eco_sessions").fetchone()[0]
            self.collect()
            self.assertEqual(self.metrics("eco")["新建池塘"],3)
            self.assertEqual(self.metrics("eco")["模拟推进天数"],turn)
            handler._run_player_command(p["player_id"],"import_save invalid")
            with self.assertRaises(sqlite3.OperationalError):
                with db:
                    stats.install(db,"duel")
            self.collect()
            self.assertEqual(self.metrics("eco")["新建池塘"],3)

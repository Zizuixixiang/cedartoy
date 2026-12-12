import copy
import json
import logging
import os
import random
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import jungle_analytics as analytics


ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "vendor/Jungle-Survival-AI/jungle.py"
PATCH = ROOT / "docs/patches/jungle-death-telemetry.patch"
DAY = 86400
NOW = 200 * DAY


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "account.db"
        sqlite3.connect(self.db).close()
        self.sidecar = self.root / analytics.SIDECAR
        self.sidecar.write_text("bleeding")

    def capture(self, action, before, dead, *, clock=8, mode="welcome", stamp=NOW-1, response=None):
        state = {"difficulty": mode, "turn": 3, "time": clock, "dead": dead,
                 "seed": 183, "x": 52, "nickname": "never-store-this-string"}
        with patch.object(analytics.time, "time", return_value=stamp), analytics.capture(self.db) as event:
            analytics.observe_commit(action, before, state, self.root)
            event.record({} if response is None else response)
            event.record({})  # A consumed observation cannot be flushed twice.

    def stats(self, period="1h"):
        return analytics.aggregate(self.db, period, now=NOW)

    def test_window_edges_utc_and_empty_read_is_read_only(self):
        pristine = self.db.read_bytes()
        for period in analytics.WINDOWS:
            result = self.stats(period)
            self.assertEqual((result["new"], result["death"], result["recover"]), (0, 0, 0))
            self.assertIsNone(result["avg_survival_hours"])
        self.assertEqual(self.db.read_bytes(), pristine)
        with self.assertRaises(ValueError):
            self.stats("60d")
        missing = self.root / "wrong.db"
        with self.assertRaises(sqlite3.OperationalError):
            analytics.aggregate(missing, "1h")
        self.assertFalse(missing.exists())
        for offset in [30*DAY+1, 30*DAY, 14*DAY, 7*DAY, DAY, 3600, 0, -1]:
            self.capture("new", None, False, stamp=NOW-offset)
        for window, expected in zip(("1h", "24h", "7d", "14d", "30d"), (1, 2, 3, 4, 5)):
            self.assertEqual(self.stats(window)["new"], expected)

    def test_duration_modes_and_private_columns(self):
        self.capture("new", True, False, mode="king")  # Confirmed restart on a dead slot.
        self.capture("recover", True, False, mode="king")
        for hours in (0, 24, 72, 168):
            self.capture("sleep", False, True, clock=8+hours, mode="king" if hours < 72 else "walk")
        result = self.stats()
        self.assertEqual((result["new"], result["death"], result["recover"]), (1, 4, 1))
        self.assertEqual(result["avg_survival_hours"], 66)
        self.assertEqual(result["by_difficulty"]["king"],
                         {"new": 1, "death": 2, "recover": 1})
        self.assertEqual(result["death_causes"]["bleeding"], 4)
        self.capture("wait", False, True, clock=300)
        self.assertEqual(self.stats()["avg_survival_hours"], 111.2)
        with closing(sqlite3.connect(self.db)) as conn:
            columns = conn.execute("PRAGMA table_info(jungle_lifecycle_events)").fetchall()
            self.assertEqual([c[1] for c in columns],
                             ["occurred_at", "difficulty", "event", "turn", "survival_hours", "cause"])
            self.assertEqual(conn.execute("SELECT DISTINCT turn FROM jungle_lifecycle_events").fetchall(), [(3,)])
            self.assertIn("idx_jungle_lifecycle_time", str(conn.execute(
                "PRAGMA index_list(jungle_lifecycle_events)").fetchall()))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE jungle_lifecycle_events SET cause='arbitrary text'")
        self.assertNotIn(b"never-store-this-string", self.db.read_bytes())

    def test_skips_ordinary_actions_failed_unpublished_duplicate_and_guest(self):
        self.capture("import", False, True)
        self.capture("export", False, True)
        self.capture("status", True, True)
        self.capture("gather", False, False)
        self.capture("recover", False, False)
        self.capture("wait", True, True)
        self.capture("new", None, False, response={"duplicate": True})
        self.capture("wait", False, True, response={"result": {"isError": True}})
        self.capture("recover", True, False, response={"error": "rejected"})
        state = {"turn": 0, "difficulty": "king", "dead": False}
        with analytics.capture(self.db):
            with analytics.capture(None) as guest:
                self.assertFalse(analytics.collecting())
                analytics.observe_commit("new", None, state, self.root)
                guest.record({})
            self.assertTrue(analytics.collecting())
            analytics.observe_commit("new", None, state, self.root)
            # Simulates an exception before the caller receives a success response.
        self.assertFalse(analytics.collecting())
        self.assertEqual(self.db.stat().st_size, 0)

    def test_missing_malformed_and_unattributable_evidence(self):
        self.sidecar.unlink()
        with self.assertLogs(analytics.logger, level=logging.WARNING) as logs:
            self.capture("wait", False, True, clock=7)
            self.sidecar.write_bytes(b"private-contents" * 5)
            self.capture("wait", False, True, clock=float("inf"))
            self.sidecar.write_bytes(b"\xff")
            self.capture("wait", False, True, clock=False)
        self.assertNotIn("private-contents", str(logs.output))
        self.assertNotIn(str(self.root), str(logs.output))
        result = self.stats()
        self.assertEqual((result["death"], result["death_causes"]["unknown"]), (3, 3))
        self.assertIsNone(result["avg_survival_hours"])

    def test_lock_contention_is_logged_and_game_response_preserved(self):
        with closing(sqlite3.connect(self.db)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            response = {"text": "complete"}
            with self.assertLogs(analytics.logger, level="WARNING") as logs:
                self.capture("new", None, False, response=response)
            self.assertIn("event write", logs.output[0])
            self.assertIn("OperationalError", logs.output[0])
            self.assertNotIn(str(self.db), logs.output[0])
            self.assertEqual(response, {"text": "complete"})
        self.assertEqual(self.stats()["new"], 0)

    def test_retention_on_insert_and_idle_prune(self):
        for stamp in (NOW-60*DAY-1, NOW-60*DAY, NOW):
            self.capture("new", None, False, stamp=stamp)
        with closing(sqlite3.connect(self.db)) as conn:
            stamps = conn.execute("SELECT occurred_at FROM jungle_lifecycle_events ORDER BY 1").fetchall()
        self.assertEqual(stamps, [(NOW-60*DAY,), (NOW,)])
        with patch.object(analytics.time, "time", return_value=NOW+60*DAY+1):
            self.assertEqual(analytics.prune(self.db), 2)
            self.assertEqual(analytics.prune(self.db), 0)

    def test_concurrent_processes_publish_and_read(self):
        script = """
import sys
import jungle_analytics as j
for turn in range(8):
    with j.capture(sys.argv[1]) as event:
        j.observe_commit('new', None, {'dead': False, 'turn': 0}, None)
        event.record({})
"""
        def writer(_):
            subprocess.run([sys.executable, "-B", "-c", script, str(self.db)], cwd=ROOT,
                           check=True, timeout=15, capture_output=True)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(writer, range(4)))
        self.assertEqual(analytics.aggregate(self.db, "24h")["new"], 32)


@unittest.skipUnless(ENGINE.is_file(), "requires Jungle CLI checkout")
class EnginePatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.original = cls.root / "upstream.py"
        cls.patched = cls.root / "jungle.py"
        shutil.copyfile(ENGINE, cls.patched)
        # Support a checkout both before and after the integration owner applies the patch.
        check = ["git", "apply", "--check", str(PATCH)]
        if subprocess.run(check, cwd=cls.root, capture_output=True).returncode:
            subprocess.run(["git", "apply", "-R", str(PATCH)], cwd=cls.root, check=True)
        shutil.copyfile(cls.patched, cls.original)
        subprocess.run(check, cwd=cls.root, check=True)
        subprocess.run(["git", "apply", str(PATCH)], cwd=cls.root, check=True)
        cls.cli(cls.original, cls.root, "new", "welcome").check_returncode()
        cls.initial = json.loads((cls.root / "save.json").read_text())
        cls.initial.update(seed=123, turn=1)

    @staticmethod
    def cli(engine, work, *args, enabled=True):
        env = {"LANG": "C.UTF-8", "JUNGLE_LEGACY_V037": "1"}
        if enabled:
            env["CEDARTOY_JUNGLE_TELEMETRY"] = "1"
        return subprocess.run([sys.executable, "-ISB", str(engine), "--save", "save.json", "--", *args],
                              cwd=work, env=env, capture_output=True, timeout=10)

    def paired(self, state, args, expected, *, enabled=True):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            results = []
            for name, engine in (("baseline", self.original), ("patched", self.patched)):
                directory = Path(tmp) / name
                directory.mkdir()
                save = directory / "save.json"
                save.write_text(json.dumps(state))
                result = self.cli(engine, directory, *args, enabled=enabled)
                result.check_returncode()
                results.append((result.returncode, result.stdout, result.stderr, save.read_bytes()))
                sidecar = directory / analytics.SIDECAR
                if name == "patched" and expected is not None:
                    self.assertEqual(sidecar.read_text(), expected)
                else:
                    self.assertFalse(sidecar.exists())
            self.assertEqual(*results)
            return json.loads(results[1][-1])

    def test_crossings_match_real_damage_and_preserve_save_and_output(self):
        for expected in analytics.CAUSES:
            with self.subTest(expected=expected):
                state = copy.deepcopy(self.initial)
                state["stats"]["health"] = 1
                args = ("wait", "1")
                if expected.endswith("_venom"):
                    state["poison_threat"] = {"kind": expected.split("_")[0], "turn": 0,
                                              "coord": f"{state['x']},{state['y']}"}
                elif expected == "direct_damage":
                    state["enemy"] = "phantom"
                    args = ("flee",)
                elif expected == "unknown":
                    state["stats"]["health"] = 0  # No positive-to-zero edge.
                    state["wounds"] = [{"limb": "leg", "type": "infection"}]
                elif expected == "nutrition_depletion":
                    state["stats"].update(health=50, carb=0, protein=0, fat=0, water=0)
                else:
                    if expected in ("dehydration", "multiple"):
                        state["stats"]["water"] = 0
                    wounds = {"bleeding": "bleed", "multiple": "bleed", "venom": "venom",
                              "infection": "infection"}
                    if expected in wounds:
                        state["wounds"] = [{"limb": "leg", "type": wounds[expected]}]
                final = self.paired(state, args, expected)
                self.assertTrue(final["dead"])

    def test_rounded_zero_health_is_alive(self):
        state = copy.deepcopy(self.initial)
        state["stats"]["health"] = .4
        self.assertFalse(self.paired(state, ("sleep", ".1"), None)["dead"])

    def test_bleed_conversion_and_partial_sleep_use_actual_lethal_tick(self):
        state = copy.deepcopy(self.initial)
        state["stats"]["health"] = 1
        state["wounds"] = [{"limb": "leg", "type": "bleed"}]
        final = self.paired(state, ("sleep", "8"), "bleeding")
        self.assertEqual(final["time"], 8.5)
        self.assertEqual(final["turn"], state["turn"] + 2)
        # The engine captures wound types before conversion this tick. The
        # persisted wound is infection but only the earlier bleed dealt damage.
        state["dirt"] = 5
        state["seed"] = next(seed for seed in range(1000)
                             if random.Random(f"{seed}:{state['turn'] + 1}").random() < .15)
        final = self.paired(state, ("wait", "1"), "bleeding")
        self.assertEqual(final["wounds"][0]["type"], "infection")

    def test_nonlethal_sleep_disabled_sidecar_and_write_failure(self):
        self.assertFalse(self.paired(self.initial, ("sleep", "1"), None)["dead"])
        state = copy.deepcopy(self.initial)
        state["stats"].update(health=1, water=0)
        self.assertTrue(self.paired(state, ("wait", "1"), None, enabled=False)["dead"])
        with tempfile.TemporaryDirectory(dir=self.root) as work:
            save = Path(work) / "save.json"
            save.write_text(json.dumps(state))
            (Path(work) / analytics.SIDECAR).mkdir()
            result = self.cli(self.patched, work, "wait", "1")
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertTrue(json.loads(save.read_text())["dead"])

    def test_staged_publish_recovery_replay_and_failed_replace(self):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            slot = Path(tmp) / "save.json"
            db = Path(tmp) / "account.db"
            sqlite3.connect(db).close()

            def execute(action, *words, fail_publish=False):
                with analytics.capture(db) as event, tempfile.TemporaryDirectory(dir=tmp) as work:
                    staged = Path(work) / "save.json"
                    before_dead = None
                    if slot.exists():
                        shutil.copyfile(slot, staged)
                        before_dead = json.loads(staged.read_text())["dead"]
                    result = self.cli(self.patched, work, action, *words)
                    if result.returncode:
                        return False
                    after = json.loads(staged.read_text())
                    with staged.open("rb") as stream:
                        os.fsync(stream.fileno())
                    os.replace(staged, Path(tmp) / "missing" / "save" if fail_publish else slot)
                    analytics.observe_commit(action, before_dead, after, work)
                    event.record({})
                    return True

            self.assertTrue(execute("new", "king"))
            state = json.loads(slot.read_text())
            state["stats"].update(health=1, water=0)
            state["camps"] = {f"{state['x']},{state['y']}": {"roof": 1}}
            slot.write_text(json.dumps(state))
            self.assertTrue(execute("save_checkpoint"))
            before = slot.read_bytes()
            with self.assertRaises(FileNotFoundError):
                execute("wait", "1", fail_publish=True)
            self.assertEqual(slot.read_bytes(), before)
            self.assertTrue(execute("wait", "1"))
            self.assertFalse(execute("wait", "1"))
            self.assertTrue(execute("recover"))
            self.assertFalse(execute("recover"))
            self.assertEqual(json.loads(slot.read_text())["time"], 8)
            self.assertTrue(execute("wait", "2"))
            result = analytics.aggregate(db, "1h")
            self.assertEqual((result["new"], result["death"], result["recover"]), (1, 2, 1))
            self.assertEqual(result["avg_survival_hours"], 1.5)
            self.assertEqual(result["death_causes"]["dehydration"], 2)


if __name__ == "__main__":
    unittest.main()

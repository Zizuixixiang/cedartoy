import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import jungle_analytics
import admin_dashboard
import server
from vendor_cmd_adapter import base, jungle
from vendor_cmd_adapter.base import VendorCmdError


class JungleTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.saves = self.root / "vendor_saves"
        for module, name, value in (
            (base, "SAVE_ROOT", self.saves), (server, "VENDOR_SAVE_ROOT", self.saves),
            (server, "SESSIONS_DB_PATH", self.root / "sessions.db"),
            (server, "TURTLE_DB_PATH", self.root / "accounts.db"),
        ):
            self.stack.enter_context(patch.object(module, name, value))
        self.player = "guest:jungletest"
        self.path = self.saves / "jungle" / self.player / "save.json"

    def play(self, action="cmd", **params):
        return jungle.play({"action": action, "player_id": self.player, **params})["text"]

    def state(self):
        return json.loads(self.play("export"))

    def test_modes_custom_read_only_and_round_trip(self):
        self.assertIn("nutrition=", self.play("difficulties"))
        self.assertFalse(self.path.parent.exists())
        self.assertIn("welcome", self.play("new"))
        for mode in sorted(jungle.MODES - {"custom"}):
            self.assertIn(mode, self.play(command="new " + mode, confirm=True))
            self.assertEqual(self.state()["difficulty"], mode)
        self.play("new", command="custom nutrition=.5 sanity=0 tribes=0 predators=0 environment=0 permadeath=1", confirm=True)
        initial = self.state()
        self.assertEqual(initial["difficulty_settings"], dict(nutrition=.5, sanity=False, tribes=False,
                         predators=False, environment=False, permadeath=True))
        before = self.path.stat()
        for cmd in ("look", "status", "blueprints locked", "sites", "bag", "help", "map",
                    "difficulty", "resources", "item stick"):
            self.assertNotIn(str(self.root), self.play(command=cmd))
        self.assertEqual(before.st_mtime_ns, self.path.stat().st_mtime_ns)
        self.assertEqual(before.st_ino, self.path.stat().st_ino)
        self.assertEqual(initial, self.state())
        self.play(command="wait 0.5")
        expected = self.state()
        self.assertEqual(expected["turn"], initial["turn"] + 1)
        with self.assertRaisesRegex(VendorCmdError, "confirm=true"):
            self.play("import", save_data=initial)
        self.play("import", save_data=json.dumps(initial), confirm=True)
        self.play(command="wait 0.5")
        self.assertEqual(expected, self.state())

    def test_rejects_invalid_commands_and_preserves_old_save_on_failure(self):
        self.play("new")
        before = self.path.read_bytes()
        for cmd in ("--save out", "status --save alternate", "bag extra", "look ../other",
                    "new custom spare=1", "new tourist nutrition=0", "wait nan", "wait 1\nbag",
                    "new --help", "hunt --legacy-v037", "--legacy-v037 hunt", "hunt shoot ../bow",
                    "filter_water 1 load /tmp/water", "mixwater 1 JUNGLE_LEGACY_V037=0",
                    "fill_trough 2 3 4", "draw_water collector ../../save.json", "item file.py", "save", "cat", "status;look", "name_animal 0 --save"):
            with self.subTest(cmd=cmd), self.assertRaises(VendorCmdError):
                self.play(command=cmd, confirm=True)
        with self.assertRaises(VendorCmdError):
            self.play(command="hunt", env={"JUNGLE_LEGACY_V037": "0"})
        with self.assertRaises(VendorCmdError):
            self.play("new", save="alternate", confirm=True)
        with self.assertRaisesRegex(VendorCmdError, "confirm=true"):
            self.play(command="new tourist")
        with self.assertRaisesRegex(VendorCmdError, "无敌人"):
            self.play(command="fight")
        for action, params in [("new", {"confirm": True}), ("cmd", {"command": "wait 1"}),
                               ("import", {"save_data": self.state(), "confirm": True})]:
            for syscall in ("fsync", "replace"):
                with self.subTest(action=action, syscall=syscall), patch.object(
                    jungle.os, syscall, side_effect=OSError("fixture")
                ), self.assertRaisesRegex(VendorCmdError, "原档已保留"):
                    self.play(action, **params)
                self.assertEqual(self.path.read_bytes(), before)
        with patch.object(jungle, "_cli", return_value="looks successful"):
            for action, params in [("new", {"confirm": True}), ("cmd", {"command": "wait 1"})]:
                with self.assertRaisesRegex(VendorCmdError, "未写入"):
                    self.play(action, **params)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cli_receives_only_game_arguments_and_isolated_environment(self):
        with patch.object(jungle.subprocess, "run", wraps=subprocess.run) as run:
            self.play("new", command="tourist")
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index(sys.executable):], [
            sys.executable, "-ISB", str(jungle.ENGINE), "--save", "save.json", "--", "new", "tourist",
        ])
        kwargs = run.call_args.kwargs
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["env"], {"LANG": "C.UTF-8", "JUNGLE_LEGACY_V037": "1"})
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(Path(kwargs["cwd"]).parent, self.path.parent)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_legacy_hunt_and_explicit_scout_use_the_correct_save_path(self):
        self.play("new", command="tourist")
        state = self.state()
        state.update(x=46, y=26, seed=1)
        self.play("import", save_data=state, confirm=True)
        self.play(command="hunt")
        self.assertNotIn("hunt_active", self.state())
        self.assertEqual(self.state()["turn"], state["turn"] + 1)
        self.play("import", save_data=state, confirm=True)
        self.play(command="hunt scout")
        scouting = self.state()
        self.assertEqual(scouting["hunt_active"]["distance"], 5)
        before = self.path.stat()
        for cmd in ("hunt status", "hunt scout", "hunt turtle"):
            self.assertIn("猎物", self.play(command=cmd))
        self.assertEqual((before.st_ino, before.st_mtime_ns),
                         (self.path.stat().st_ino, self.path.stat().st_mtime_ns))
        self.assertEqual(self.state(), scouting)
        self.play(command="hunt leave")
        self.assertNotIn("hunt_active", self.state())

    def test_v046_positional_commands(self):
        for cmd in (
            "hunt turtle", "hunt approach", "hunt shoot bamboo_bow", "hunt axe stone_axe",
            "hunt knife", "hunt track", "tie_animal", "carry_animal", "drop_animal",
            "pen_animal", "untie_animal 0", "whistle 1", "filter_status",
            "filter_water", "filter_water dirty_water", "filter_water 11", "filter_water 11 .5",
            "filter_water 11 load", "filter_water 11 load 2.5", "filter_water 11 12",
            "filter_water 11 12 2.5", "draw_water rain", "draw_water mud_filter 12 2.5",
            "mixwater 11 2.5", "fill_trough 11", "water_animals 11 2.5",
            "pottery big_bowl", "pottery bottle", "pottery pot", "pottery ceramic_jar",
        ):
            with self.subTest(cmd=cmd):
                action, *words = cmd.split()
                self.assertEqual(jungle._command({"action": "cmd", "command": cmd}), (action, words))

    def test_first_write_failure_and_directory_alias_leave_other_slots_untouched(self):
        with patch.object(jungle.os, "fsync", side_effect=OSError("fixture")), self.assertRaises(VendorCmdError):
            self.play("new")
        self.assertFalse(self.path.parent.exists())
        other = self.path.parent.with_name("901")
        other.mkdir()
        self.path.parent.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(VendorCmdError, "路径无效"):
            self.play("new")
        self.assertEqual(list(other.iterdir()), [])
        with self.assertRaises(VendorCmdError):
            jungle.play({"player_id": "../901", "action": "new"})

    def test_corrupt_file_and_invalid_import(self):
        self.play("new")
        before = self.path.read_bytes()
        for bad in ({"junk": 1}, {**self.state(), "difficulty": []},
                    {**self.state(), "checkpoint": {}}, {**self.state(), "stats": {}},
                    {**self.state(), "difficulty_settings": {"nutrition": 0}}):
            with self.assertRaises(VendorCmdError):
                self.play("import", save_data=bad, confirm=True)
            self.assertEqual(self.path.read_bytes(), before)
        for bad in (b"oops", b"{}", b"\xff"):
            self.path.write_bytes(bad)
            for action in ("status", "new", "import"):
                params = dict(confirm=True) if action != "status" else {}
                with self.assertRaisesRegex(VendorCmdError, "损坏"):
                    self.play(action, **params)
            self.assertEqual(self.path.read_bytes(), bad)
            self.assertEqual(self.path.with_suffix(".corrupt").read_bytes(), b"oops")

    def test_checkpoint_death_recovery_and_permadeath(self):
        self.play("new", command="king")
        with self.assertRaisesRegex(VendorCmdError, "屋顶"):
            self.play("save_checkpoint")
        state = self.state()
        state["camps"][f"{state['x']},{state['y']}"] = {"roof": 1}
        self.play("import", save_data=state, confirm=True)
        self.assertIn("保存复活点", self.play("save_checkpoint"))
        checkpoint = self.state()["checkpoint"]
        for mode in ("king", "green_hell"):
            if mode == "green_hell":
                self.play("new", command=mode, confirm=True)
                with self.assertRaisesRegex(VendorCmdError, "永久死亡"):
                    self.play("save_checkpoint")
            state = self.state()
            state["stats"].update(health=1, water=0)
            self.play("import", save_data=state, confirm=True)
            self.assertIn("死亡", self.play(command="wait 1"))
            self.assertTrue(self.state()["dead"])
            with self.assertRaisesRegex(VendorCmdError, "已死亡"):
                self.play(command="gather stick")
            if mode == "king":
                self.play("recover")
                recovered = self.state()
                for key in ("turn", "time", "seed", "stats", "bag", "dead"):
                    self.assertEqual(recovered[key], checkpoint[key])
            else:
                with self.assertRaisesRegex(VendorCmdError, "永久死亡"):
                    self.play("recover")
                self.assertTrue(self.state()["dead"])

    def test_parallel_new_and_mutations_are_serialized_across_processes(self):
        script = """
import sys
from pathlib import Path
from vendor_cmd_adapter import base, jungle
base.SAVE_ROOT = Path(sys.argv[1])
try:
    print(jungle.play({"player_id":sys.argv[2],"action":"cmd","command":sys.argv[3]})["text"])
except base.VendorCmdError as exc:
    print(str(exc))
    sys.exit(1)
"""
        def run(command):
            return subprocess.run([sys.executable, "-c", script, str(self.saves), self.player, command],
                                  capture_output=True, text=True, timeout=20)
        with ThreadPoolExecutor(4) as pool:
            openings = list(pool.map(run, ["new tourist"] * 4))
            self.assertEqual(sum(p.returncode == 0 for p in openings), 1)
            self.assertTrue(all("confirm=true" in p.stdout for p in openings if p.returncode))
            turns = list(pool.map(run, ["wait 1"] * 4))
        self.assertTrue(all(p.returncode == 0 for p in turns))
        self.assertEqual(self.state()["time"], 12.0)
        self.assertEqual(self.state()["turn"], 4)

    def test_root_mcp_auth_slots_account_and_admin_aggregates(self):
        # Real tokens and database-backed accounting, entirely in the fixture.
        with server._db_connect() as conn:
            conn.executescript("""
                CREATE TABLE toy_users(id INTEGER PRIMARY KEY, username TEXT, is_ai INTEGER,
                    deleted_at TEXT, last_active_at TEXT, is_admin INTEGER DEFAULT 0);
                INSERT INTO toy_users(id,username,is_ai) VALUES (901,'one',1),(902,'901',1);
            """)
            server._init_account_security_schema(conn)
        tokens = [server._create_account_token({"id": uid, "is_ai": True}) for uid in (901, 902)]
        # Unrelated satellites and legacy migrations must never inspect live stores.
        for name in ("_auto_migrate_legacy_account_saves", "_stamp_save_owner",
                     "_anti_addiction_context", "_anti_addiction_preflight", "_anti_addiction_record_success",
                     "_play_announcements", "_feedback_unread_reminder", "_mcp_forced_announcement", "_duel_unread_request_reminder"):
            self.stack.enter_context(patch.object(server, name, return_value=None))
        for name in (*server.VENDOR_GAMES, "workkk", "camping_plaza"):
            if name != "jungle":
                adapter = getattr(server, name + "_adapter", None)
                if adapter and hasattr(adapter, "save_summary"):
                    self.stack.enter_context(patch.object(adapter, "save_summary", return_value=None))
        for name in ("_garden_cat_save_summary", "_workkk_save_summary", "_camping_plaza_save_summary"):
            self.stack.enter_context(patch.object(server, name, return_value=None))

        def call(tool, arguments, *, path_token=None, bearer_token=None, error=False):
            reply = server._handle_root_mcp({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": tool, "arguments": arguments}}, path_token=path_token, bearer_token=bearer_token)
            if error and "error" in reply:
                return reply["error"]["message"]
            self.assertIn("result", reply, reply)
            result = reply["result"]
            self.assertEqual(result["isError"], error, result)
            return result["content"][0]["text"]

        self.assertIn("jungle·雨林求生·忍柒&许衡", call("list_games", {}))
        self.assertIn("11369380672", call("get_guide", {"game": "jungle"}))
        def play(action, params, **auth):
            return call("play", {"game": "jungle", "action": action, "params": params}, **auth)
        for token, slot, mode in ((tokens[0], 2, "tourist"), (tokens[0], 1, "walk"), (tokens[1], 2, "king")):
            result = json.loads(play("new", {"slot": slot, "command": mode, "player_id": "902"},
                                     path_token=token))
            self.assertEqual(result["slot"], slot)
            self.assertEqual(result["text"].count("难度:"), 1)
            self.assertIn(mode, result["text"])
        play("cmd", {"slot": 2, "player_id": "902:2", "command": "wait 1"}, bearer_token=tokens[0])
        self.assertIn("09:00", play("cmd", {"slot": 2, "command": "look"}, bearer_token=tokens[0]))
        self.assertIn("08:00", play("status", {"slot": 2}, bearer_token=tokens[1]))
        for invalid in ("901:2", "../901", "guest:space "):
            play("status", {"player_id": invalid}, error=True)
        guest = json.loads(play("new", {"player_id": "901", "slot": 2}))
        self.assertIn("认领码", guest["guest_save_notice"])
        self.assertTrue((self.saves / "jungle/guest:901/save.json").is_file())

        account = json.loads(call("account", {"action": "my_saves"}, bearer_token=tokens[0]))
        self.assertEqual([(s["slot"], s["turn"]) for s in account["saves"]["jungle"]["slots"]], [(1, 0), (2, 1)])
        other = json.loads(call("account", {"action": "my_saves"}, bearer_token=tokens[1]))
        self.assertEqual([s["slot"] for s in other["saves"]["jungle"]["slots"]], [2])
        self.assertEqual(server._vendor_save_stats("jungle")["save_count"], 4)
        window = admin_dashboard.range_window("1h", datetime.now(timezone.utc) + timedelta(seconds=1))
        overview = admin_dashboard._collect_overview(server.SESSIONS_DB_PATH, window, server._activity_catalog(),
                                                    lambda: {"jungle": server._vendor_save_stats("jungle")})
        self.assertEqual(overview["games"], [{"game": "jungle", "name": "雨林求生", "active_users": 2,
                         "human_users": 0, "ai_users": 2, "operations": 4, "save_count": 4}])
        deleted = call("account", {"action": "delete_save", "game": "jungle", "slot": 2, "confirm": True},
                       bearer_token=tokens[0])
        self.assertNotIn("vendor_saves", deleted)
        self.assertFalse((self.saves / "jungle/901:2").exists())
        self.assertEqual(server._vendor_save_stats("jungle")["save_count"], 3)
        with server._db_connect() as conn:
            claim_code = conn.execute("SELECT code FROM guest_claim_codes WHERE guest_player_id='guest:901'").fetchone()[0]
        claim = json.loads(call("account", {"action": "claim", "slot": 5, "claim_code": claim_code},
                                bearer_token=tokens[0]))
        self.assertEqual(claim["migrated"], ["jungle"])
        self.assertIn("welcome", play("status", {"slot": 5}, bearer_token=tokens[0]))
        self.assertIn("已认领", play("status", {"player_id": "901"}, error=True))
        self.assertEqual(server._vendor_save_stats("jungle")["save_count"], 3)

        with patch.dict(os.environ, {"JUNGLE_AUTHOR_USER_IDS": "902"}):
            def stats():
                return json.loads(play("stats", {}, bearer_token=tokens[1]))

            report = stats()
            self.assertEqual((report["ai_users"], report["operations"], report["lifecycle"]["new"]), (2, 4, 3))
            # Give the real CLI a recoverable checkpoint on the authorized player's slot.
            slot = {"slot": 2}
            state = json.loads(json.loads(play("export", slot, bearer_token=tokens[1]))["text"])
            state["stats"].update(health=1, water=0)
            state["checkpoint"] = {k: v for k, v in state.items() if k != "checkpoint"}
            play("import", {**slot, "save_data": state, "confirm": True}, bearer_token=tokens[1])
            play("cmd", {**slot, "command": "wait 1"}, bearer_token=tokens[1])
            play("cmd", {**slot, "command": "wait 1"}, bearer_token=tokens[1], error=True)
            play("recover", slot, bearer_token=tokens[1])
            report = stats()
            self.assertEqual(report["operations"], 6)
            life = report["lifecycle"]
            self.assertEqual(life["by_difficulty"]["king"], {"new": 1, "death": 1, "recover": 1})
            self.assertEqual(life["avg_survival_hours"], 1)
            cause = "dehydration" if "CEDARTOY_JUNGLE_TELEMETRY" in jungle.ENGINE.read_text() else "unknown"
            self.assertEqual(life["death_causes"][cause], 1)
            with patch.object(jungle_analytics, "_insert", side_effect=OSError), self.assertLogs(jungle_analytics.logger):
                play("cmd", {**slot, "command": "wait 1"}, bearer_token=tokens[1])
            self.assertTrue(json.loads((self.saves / "jungle/902:2/save.json").read_text())["dead"])
            self.assertEqual(stats()["lifecycle"]["death"], 1)

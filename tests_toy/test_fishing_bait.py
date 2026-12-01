import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from vendor_cmd_adapter import base, fishing
from vendor_cmd_adapter.guides import GUIDES


class FishingBaitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for module in (base, fishing):
            save_root = patch.object(module, "SAVE_ROOT", Path(folder.name))
            save_root.start()
            self.addCleanup(save_root.stop)
        self.player = "guest:baitcheck"

    def play(self, action, player=None, **params):
        return fishing.play(dict(action=action, player_id=player or self.player, **params))["text"]

    def saved(self, player=None):
        return json.loads(self.play("export", player))

    def prepare(self, points=8, inventory=None, player=None):
        # 该种子的前五竿正常消耗鱼饵，也不会获得点数奖励。
        self.play("new", player, seed=5290, confirm=True)
        state = self.saved(player)
        state.update(points=points, bait_inventory=inventory or {})
        self.play("import", player, save_data=state, confirm=True)
        return state

    def test_claim_and_claim_again_after_five_casts(self):
        before = self.prepare(inventory={"basic_worm": 0, "glow_bait": 0})
        claim_hint = 'play(game="fishing", action="claim_bait") 免费领 5 条普通蚯蚓'
        self.assertIn(claim_hint, GUIDES["fishing"])
        for command in ("cast", "buy basic_worm", "status"):
            self.assertIn(claim_hint, self.play("cmd", command=command))
        self.assertIn("已免费领取 5 条普通蚯蚓", self.play("claim_bait"))
        before["bait_inventory"]["basic_worm"] = 5
        self.assertEqual(self.saved(), before)
        self.assertIn("还有可用鱼饵", self.play("claim_bait"))
        self.assertEqual(self.saved(), before)
        self.assertNotIn("claim_bait", self.play("cmd", command="status"))

        for cast in range(1, 6):
            result = self.play("cmd", command="cast")
            after_cast = self.saved()
            self.assertEqual(after_cast["turn"], before["turn"] + cast)
            self.assertEqual(after_cast["points"], 8)
            self.assertEqual(after_cast["bait_inventory"]["basic_worm"], 5 - cast)
            if cast < 5:
                self.assertNotIn("claim_bait", result)
                self.assertIn("还有可用鱼饵", self.play("claim_bait"))
        self.assertIn(claim_hint, result)
        self.assertIn("已免费领取 5 条普通蚯蚓", self.play("claim_bait"))
        after_cast["bait_inventory"]["basic_worm"] = 5
        self.assertEqual(self.saved(), after_cast)

    def test_refuses_affordable_bait_or_existing_other_bait(self):
        for points, inventory, reason in (
            (10, {}, "余额足够"),
            (11, {}, "余额足够"),
            (8, {"basic_worm": 0, "glow_bait": 1}, "还有可用鱼饵"),
        ):
            with self.subTest(points=points, inventory=inventory):
                before = self.prepare(points, inventory)
                self.assertIn(reason, self.play("claim_bait"))
                self.assertNotIn("claim_bait", self.play("cmd", command="status"))
                self.assertEqual(self.saved(), before)

    def test_independent_slots_and_guest(self):
        for player in ("42", "42:2", self.player):
            self.prepare(player=player)
        self.play("claim_bait", "42:2")
        self.assertEqual(self.saved("42:2")["bait_inventory"], {"basic_worm": 5})
        for player in ("42", self.player):
            self.assertEqual(self.saved(player)["bait_inventory"], {})
            self.assertIn("已免费领取 5 条普通蚯蚓", self.play("claim_bait", player))

    def test_concurrent_claims_only_grant_once(self):
        before = self.prepare()
        start = Barrier(6)

        def claim():
            start.wait(timeout=10)
            return self.play("claim_bait")

        with ThreadPoolExecutor(max_workers=start.parties) as workers:
            requests = [workers.submit(claim) for _ in range(start.parties)]
            results = [request.result() for request in requests]
        self.assertEqual(sum("已免费领取 5 条普通蚯蚓" in result for result in results), 1)
        self.assertEqual(sum("还有可用鱼饵" in result for result in results), len(results) - 1)
        before["bait_inventory"]["basic_worm"] = 5
        self.assertEqual(self.saved(), before)

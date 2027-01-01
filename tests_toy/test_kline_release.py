"""Offline input checks and optional real 889bfb00 worker regression."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests_toy import test_kline_tea as fixture
from kline_tea.prepare import APPROVED, copy_market, prepare

tea = fixture.tea
SOURCE = os.getenv("KLINE_TEST_PRODUCTION_SOURCE")
MARKET = os.getenv("KLINE_TEST_MARKET_DIR")
NODE = os.getenv("KLINE_TEST_NODE")


class ReleaseInputs(unittest.TestCase):
    http = fixture.harness.JungleAuthorStats.call

    @unittest.skipUnless(NODE, "requires Node 22")
    def test_save_counter(self):
        script = Path(__file__).with_name("kline_save_count.mjs").resolve()
        with tempfile.TemporaryDirectory() as tmp:
            # Node's permission model disallows creating symlinks in the worker.
            saves = Path(tmp) / "production/saves"
            saves.mkdir(parents=True)
            (saves / ("6" * 64 + ".sqlite")).symlink_to(Path(tmp) / "review/saves" / f"{1:064x}.sqlite")
            subprocess.run([NODE, "--permission", "--allow-fs-read=" + str(script),
                            "--allow-fs-read=" + str(tea.ROOT.resolve()), "--allow-fs-read=" + tmp,
                            "--allow-fs-write=" + tmp, str(script), tmp], env={}, check=True)

    def test_production_grants(self):
        fixture.harness.JungleAuthorStats.setUp(self)
        with patch.dict(os.environ, KLINE_TEA_MODE="production", KLINE_TEA_RUNTIME=str(self.db.parent),
                        KLINE_TEA_AUTHOR_USER_IDS="11,13", KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS="11,12"):
            for uid in (11, 12):
                self.assertEqual(self.http(fixture.stats.ACCESS, uid)[1],
                                 dict(allowed=True, stats=True, feedback=True, handle=True))
            self.assertEqual(self.http(fixture.stats.ACCESS, 14)[0], 403)
            self.assertEqual(self.http(fixture.stats.ACCESS, 13)[0], 403)
            self.assertEqual(fixture.feedback.grants(fixture.server, dict(id=13, is_ai=True)), (False, False))
            with patch.dict(os.environ, KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS="11"):
                self.assertFalse(self.http(fixture.stats.ACCESS, 12)[1]["handle"])
                self.assertEqual(self.http(fixture.stats.FEEDBACK, 12, {"action":"close"})[0], 403)
            with patch.dict(os.environ, KLINE_TEA_AUTHOR_USER_IDS="13"):
                self.assertEqual(self.http(fixture.stats.ACCESS, 11)[1],
                                 dict(allowed=True, stats=False, feedback=True, handle=True))

    def test_modes(self):
        self.assertEqual(APPROVED, "889bfb0009de94b5179d75806ca3ad9558a4f67d")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for mode, market in (("review", root), ("production", None), ("unknown", None)):
                with self.assertRaises(SystemExit):
                    prepare(root / "source", root / "output", "/unused", mode, market)
            self.assertFalse((root / "output").exists())
            with patch.dict(os.environ, KLINE_TEA_MODE="production", KLINE_TEA_RUNTIME=""):
                self.assertFalse(tea.enabled())
            with patch.dict(os.environ, KLINE_TEA_MODE="production", KLINE_TEA_RUNTIME=tmp):
                self.assertTrue(tea.production())
                self.assertEqual(tea.runtime(), (root, "production"))

    @unittest.skipUnless(SOURCE and MARKET, "requires offline market and pinned source")
    def test_exact_market_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "market.sha256"
            shutil.copyfile(Path(SOURCE) / manifest.name, manifest)
            copy_market(Path(MARKET), root)
            paths = sorted(p for p in (root / "data").rglob("*") if p.is_file())
            self.assertEqual(len(paths), 100)
            for row in manifest.read_text().splitlines():
                digest, name = row.split("  ")
                self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), digest)

            # All mutations are on the disposable verified copy.
            data = root / "data"
            target = root / "other"
            target.mkdir()
            shutil.copyfile(manifest, target / manifest.name)
            for name in ("990001.csv", "expanded-stocks.json", "stocks/990007.csv", "stock-series/extra.json"):
                extra = data / name
                extra.touch()
                with self.assertRaises(SystemExit):
                    copy_market(data, target)
                extra.unlink()
            victim = paths[0]
            saved = victim.read_bytes()
            victim.unlink()
            with self.assertRaises(SystemExit):
                copy_market(data, target)
            victim.symlink_to(Path(MARKET) / victim.name)
            with self.assertRaises(SystemExit):
                copy_market(data, target)
            victim.unlink()
            victim.write_bytes(saved + b"!")
            with self.assertRaisesRegex(SystemExit, "checksum"):
                copy_market(data, target)
            manifest.write_text("0" * 64 + "  data/../outside\n")
            with self.assertRaisesRegex(SystemExit, "manifest"):
                copy_market(data, root)

    @unittest.skipUnless(NODE and SOURCE and os.getenv("KLINE_TEST_SOURCE"), "requires both page fixtures")
    def test_page_contracts(self):
        script = Path(__file__).with_name("kline_page_contract.mjs").resolve()
        subprocess.run([NODE, "--permission", "--allow-fs-read=" + str(script),
                        "--allow-fs-read=" + str(tea.ROOT.resolve()), "--allow-fs-read=" + SOURCE,
                        "--allow-fs-read=" + os.environ["KLINE_TEST_SOURCE"], str(script),
                        SOURCE, os.environ["KLINE_TEST_SOURCE"]], env={}, check=True)


class Production(fixture.WorkerCase):
    mode = "production"
    test_roles_sharing_and_rebind = fixture.Integration.test_roles_sharing_and_rebind
    test_rounds_persistence = fixture.Integration.test_rounds_persistence
    test_gateway_boundaries = fixture.Integration.test_gateway_boundaries
    test_grants_and_feedback = fixture.Integration.test_grants_and_feedback
    test_guestbook_workflow_and_revocation = fixture.Integration.test_guestbook_workflow_and_revocation
    test_empty_author_lists = fixture.Integration.test_empty_author_lists

    def test_release_and_art(self):
        self.assertEqual(json.loads((self.release / "cedar.json").read_text())["commit"], APPROVED)
        self.assertEqual(len(list((self.release / "data").glob("*.csv"))), 16)
        self.assertEqual(len(list((self.release / "data/stock-series").glob("*.json"))), 83)
        page = self.web("/")["page"]
        self.assertIn('id="market-sources"', page)
        self.assertNotIn("/art/settlement/", page)
        self.assertNotIn("gallery-original", page)
        path = "/api/tea-art/"
        for key in ("human-extremeWin", "agent-smallLoss", "duo-BB01"):
            for prefix, directory in (("phone-thumb-", "agent"), ("phone-", "phone")):
                image = self.web(path + prefix + key)["image"]
                self.assertEqual(base64.b64decode(image.split(",")[1]),
                                 (self.release / "art" / directory / (key + ".webp")).read_bytes())
                self.assertNotIn(image, page)
        for key in ("PP01", "PP02", "LL01", "LL03", "LB01", "original-LB01"):
            self.assertTrue(self.web(path + "phone-duel-" + key)["image"].startswith("data:image/webp;"))
        for key in ("phone-human-extremewin", "phone-thumb-duo-bb01", "../profiles", "__proto__"):
            self.web(path + key, code=400)
        for uid, code in ((None, 401), (13, 403)):
            self.web(path + "phone-agent-smallLoss", who=uid, code=code)
        self.assertFalse(list((self.runtime / "production/saves").iterdir()))
        self.assertIn("Tushare", self.rpc("tea_scene", dict(op="tea_credits", args={}))["credits"])

    def test_retired_notice(self):
        human = self.web("/api/notifications", who=14)
        agent = self.rpc("tea_scene", dict(op="game_notifications", args={"include_read": True}), who=16)
        for messages in (human, agent):
            self.assertNotIn("2026-12-27-light-r2", str(messages))
            self.assertNotIn("茶话会瘦身了", str(messages))

    def test_inline_gallery_help(self):
        usage = self.rpc("tea_scene", dict(op="tea_gallery"))["usage"]
        guide = self.rpc("tea_scene", dict(op="tea_guide", args={"topic": "training"}))["guide"]
        for text in (usage, guide):
            self.assertIn("直接看图", text)
            self.assertNotIn("备用链接", text)

    def test_unlocked_images_and_family_saves(self):
        def gallery(uid, *, ok=False, image=True):
            args = dict(kind="watch", card_id="idle", image=image)
            return self.rpc("tea_scene", dict(op="tea_gallery", args=args), uid,
                            path=True, ok=ok, content=True)

        self.assertEqual([x["type"] for x in gallery(13)], ["text"])
        card = tea.PAGE + "card"
        self.assertEqual(self.http(card)[1]["metric"], 0)
        game = self.rpc("game_start", dict(mode="agent_solo", market_type="stock", trading_days=15))
        for _ in range(15):
            game = self.rpc("game_move", {**game["nextMove"]["arguments"], "action":"skip"})
        self.assertEqual(self.http(card)[1]["metric"], 1)
        self.assertEqual(self.http(card, 14)[1]["metric"], 1)
        self.assertEqual([x["type"] for x in gallery(13, ok=True, image=False)], ["text"])
        for uid in (15, 16):
            self.assertEqual([x["type"] for x in gallery(uid)], ["text"])
        image, = [x for x in gallery(13, ok=True) if x["type"] == "image"]
        self.assertEqual(base64.b64decode(image["data"]), (self.release / "art/agent/agent-idle.webp").read_bytes())
        self.rpc("game_start", dict(mode="agent_solo", market_type="etf", trading_days=15), 16)
        self.assertEqual(self.http(card)[1]["metric"], 2)
        self.assertEqual(self.http(card, 14)[1]["metric"], 2)
        self.assertFalse((self.runtime / "review").exists())

    def test_site_save_count(self):
        def check(total):
            for user in (11, 12, 14):
                self.assertEqual(self.http(tea.PAGE + "card", user), (200, tea.card(total)))

        check(0)
        self.assertFalse(list((self.runtime / "production/saves").iterdir()))
        self.web("/api/profiles")
        self.rpc("player_profiles", who=16)
        check(0)
        self.web("/api/solo", {"action":"new", "turns":15})
        check(1)
        for uid in (13, 13, 15, 16):
            self.rpc("game_start", {"mode":"agent_solo", "trading_days":15}, who=uid)
        check(2)
        with fixture.server._db_connect() as db:
            db.execute("DELETE FROM user_bindings WHERE ai_user_id=15")
        self.rpc("game_start", {"mode":"agent_solo", "trading_days":15}, who=15)
        check(3)
        self.stop_worker()
        self.start_worker()
        check(3)

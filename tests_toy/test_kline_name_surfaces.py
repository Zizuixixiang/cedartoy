"""Private preview name contract. Run with python3 -m unittest tests_toy.test_kline_name_surfaces.

Real web and root MCP handlers, disposable accounts, no worker or network required.
Replay reduced 494ec02b responses at the exchange boundary. Only the two explicit
arguments to each response builder represent generated labels. Captured free text
deliberately contains the same aliases, including inside notification excerpts.
"""
import json
import os
import sqlite3
import time
import unittest
from unittest.mock import patch

from tests_toy import test_kline_tea as fixture

tea, server = fixture.tea, fixture.server
A, B = "合成青竹", "合成白露"


class NameSurfaces(unittest.TestCase):
    maxDiff = None
    http = fixture.Integration.http
    web = fixture.Integration.web
    rpc = fixture.Integration.rpc

    def setUp(self):
        fixture.harness.JungleAuthorStats.setUp(self)
        self.stack.enter_context(patch.dict(os.environ, KLINE_TEA_MODE="preview"))
        self.stack.enter_context(patch.object(tea.preview, "config", return_value=(11, b"x" * 32)))
        self.stack.enter_context(patch.object(tea.preview, "RUNTIME", self.db.parent))
        self.stack.enter_context(patch.object(tea.preview, "FEEDBACK_WRITE", self.db.parent / "off"))
        with server._db_connect() as db:
            db.executescript("""
                ALTER TABLE toy_users ADD COLUMN deletion_requested_at_epoch INTEGER;
                ALTER TABLE toy_users ADD COLUMN scheduled_delete_at_epoch INTEGER;
                UPDATE toy_users SET is_admin=1 WHERE id IN (11,13);
                INSERT INTO toy_users(id,username,is_ai,is_admin) VALUES(15,'SecondAI',1,1);
                CREATE TABLE user_bindings(id INTEGER PRIMARY KEY AUTOINCREMENT,
                    human_user_id INTEGER, ai_user_id INTEGER, created_at TEXT DEFAULT '2001-01-01');
                INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,13),(11,15);
            """)
            db.executemany("UPDATE toy_users SET username=? WHERE id=?", [(A, 13), (B, 15)])
            row = db.execute("SELECT * FROM toy_users WHERE id=15").fetchone()
            self.tokens[15] = server._issue_initial_account_token_in_transaction(db, dict(row))
        self.a, self.b = [tea.identity(server, {"id": uid})["profile"] for uid in (13, 15)]
        self.x, self.y = ["小机·" + pid[:6] for pid in (self.a, self.b)]
        self.body = self.x + "；" + self.y
        self.exchange = self.stack.enter_context(patch.object(tea, "exchange"))

    def check(self, route, build, args=None, *, uid=13, code=200, names=(A, B)):
        """Compare the entire response so IDs, role tokens and quoted text cannot drift."""
        with self.subTest(route=route, args=args, uid=uid, names=names):
            payload = build(self.x, self.y)
            web = route.startswith("/")
            self.exchange.reset_mock()
            self.exchange.return_value = payload if web else {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
            result = (self.web(route, args, code=code) if web else
                      self.rpc(route, args, who=uid, path=uid == 15))
            self.exchange.assert_called_once()
            sent = self.exchange.call_args.kwargs
            for real in (A, B, *names):
                self.assertNotIn(real, str(sent))
            self.assertEqual(sent["identity"]["profile"], None if web else {13: self.a, 15: self.b}[uid])
            self.assertEqual(result, build(*names))

    def test_radar_notes_and_review_threads(self):
        self.check("/api/agent-movement", lambda a, b: {"profiles": [
            {"id": self.b, "name": b, "active": []}, {"id": self.a, "name": a, "active": []}]})

        def notes(a, b):
            return dict(profile_id=self.b, agent_name=b,
                        notes=[dict(title=self.y, body=self.body, rounds=[dict(name=self.x)])])

        def thread(a, b):
            return dict(profile_id=self.b, agentName=b, humanName="玩家", root=self.y,
                        humanNote=self.y, replies=[dict(sender="agent", body=self.body)])

        self.check("/api/tea-notes?profile_id=" + self.b, notes)
        self.check("tea_scene", notes, dict(op="tea_notes", args=dict(action="list", detail="full")), uid=15)
        self.check("/api/review-thread", thread, dict(kind="solo", round="abcd1234",
                                                     profile_id=self.b, subject="human_note"))
        self.check("tea_scene", thread, dict(op="tea_social", args=dict(
            action="discussion", mode="human_solo", round="abcd1234", subject="human_note")), uid=15)

    def test_replay_has_two_commenters_and_like_lists(self):
        self.check("/api/replays?round=abcd1234", lambda a, b: dict(
            note=self.body, market=dict(name=self.x), tags=[self.y],
            humanLikedBy=[dict(id=self.b, name=b)],
            humanPerformanceLikes=[dict(subject="round", profiles=[dict(id=self.a, name=a)])],
            machineComments=[dict(profile_id=self.a, name=a, body=self.y),
                             dict(profile_id=self.b, name=b, body=self.x)]))
        self.check("/api/solo/watch?profile_id=" + self.b, lambda a, b: dict(
            peerDiscussion=dict(owner_id=self.b, subject_names=dict(agent=b, human="玩家"),
                                likes=[dict(author_id=self.a, name=a)],
                                comments=[dict(author_id=self.a, name=a, body=self.body)])))

    def test_wait_and_failed_restart(self):
        path = "/api/player/v3?profile_id=" + self.b
        for template, seat in [("你已走完这局，等{}走完一起对答案。", "xixi"),
                               ("{}已走完这局，正等你走完一起对答案。", "yuan")]:
            def waiting(a, b):
                notice = template.format(b)
                confirm = dict(finishedSeat=seat, message=notice + "重开会放弃这局进度。确定重开一局吗？")
                return dict(finishNotice=notice, restartConfirmation=confirm)

            def error(a, b):
                confirm = waiting(a, b)["restartConfirmation"]
                return dict(error=confirm["message"], restartConfirmation=confirm)

            self.check(path, waiting)
            self.check(path, error, dict(action="restart", round="abcd1234", mode="independent"), code=400)

    def test_settlement_and_gallery_follow_rename(self):
        def card(a, b):
            return dict(duelCard=dict(cardId="NN01", names=dict(human="玩家", agent=b)),
                        market=dict(name=self.y), yuanReview=self.body)

        self.check("/api/player/v3?profile_id=" + self.b, card)
        with server._db_connect() as db:
            db.execute("UPDATE toy_users SET username='合成冬至' WHERE id=15")
        names = (A, "合成冬至")
        self.check("/api/replays?profile_id=" + self.b + "&round=abcd1234", card, names=names)
        self.check("/api/duel-gallery?profile_id=" + self.b,
                   lambda a, b: {"NN01": dict(first=card(a, b), count=1)}, names=names)
        self.check("game_state", card, dict(mode="independent", detail="full"), uid=15, names=names)

    def test_board_rank_and_notifications(self):
        def board(a, b):
            return dict(post=dict(author=b, body=self.body), replies=[
                dict(author=a, reply_to=b, body=self.x), dict(author="已离席", body=self.y)])

        self.check("/api/tea-social", board, dict(action="board", board_action="read", post_id="1"))
        self.check("tea_scene", board, dict(op="tea_board", args=dict(action="read", post_id="1")))
        self.check("/api/tea-social", lambda a, b: dict(owner_id=self.b, name=b,
                   reminders=[dict(title=self.y)]), dict(action="settings", target_profile_id=self.b))
        self.check("/api/tea-social", lambda a, b: dict(people=[
            dict(profile_id="human", name="玩家"), dict(profile_id=self.b, name=b),
            dict(profile_id=self.a, name=a)]), dict(action="people"))
        self.check("/api/tea-social", lambda a, b: dict(boards={"论剑榜": [dict(name=b, rank=1)]},
                   training=[dict(name=a, rounds=1)], rows=[dict(name=b), dict(name=a)]), dict(action="rank"))
        # The notification navigates to A's table. The author is B (worker.js:1320).
        self.check("/api/notifications", lambda a, b: dict(items=[
            dict(category="peer_post", mode="board", name=b, profile_id=self.a, message="发布了新的茶间闲话"),
            dict(category="comment", name=a, profile_id=self.a, preview=self.body)]))
        self.check("/api/tea-social", lambda a, b: dict(items=[dict(
            author_id=self.b, author_name=b, owner_id="human", kind="post")]), dict(action="inbox"))

    def test_peer_review_and_training_distinguish_caller_from_owner(self):
        def players(a, b):
            return dict(caller=dict(role="agent", profile_id=self.a, name=a),
                        queried_players=[dict(role="agent", profile_id=self.b, name=b)])

        def shared(a, b):
            return dict(owner_id=self.b, owner_name=b, players=[dict(role="agent", name=b)],
                        market=dict(name=self.x))

        self.check("/api/tea-social", lambda a, b: dict(rounds=[shared(a, b)]),
                   dict(action="list", share_mode="agent_solo", target_profile_id=self.b))
        self.check("game_review", lambda a, b: dict(**players(a, b), records=[shared(a, b)]),
                   dict(mode="agent_solo", target_profile_id=self.b))
        self.check("game_review", lambda a, b: dict(caller=players(a, b)["caller"],
                   queried_players=[dict(role="human", name="玩家"), *players(a, b)["queried_players"]],
                   chat=[dict(sender=b, body=self.body)], peerDiscussion=dict(subject_names=dict(agent=b, human="玩家"))),
                   dict(mode="independent", target_profile_id=self.b, round="abcd1234"))
        self.check("tea_scene", lambda a, b: dict(**players(a, b), training_scope=dict(
            paired_agent=dict(profile_id=self.b, role="agent", name=b))),
            dict(op="tea_training", args=dict(kind="duel", player="agent", target_profile_id=self.b)))
        # leanReview normally drops these two keys. Preserve compatibility if retained.
        self.check("game_review", lambda a, b: dict(review_profile=dict(
            profile_id=self.a, agent_name=a, human_name="玩家"), player_names=dict(agent=a, human="玩家"),
            summary=self.body), dict(mode="agent_solo", round="abcd1234"))

    def test_mcp_identity_chat_and_quoted_mail(self):
        self.check("player_profiles", lambda a, b: dict(profile=dict(id=self.b, name=b)), uid=15)
        self.check("game_wait", lambda a, b: dict(identity=dict(role="agent", profile_id=self.a, name=a),
                   phase="playing", mode="sync"), dict(seat="fixture", detail="full"))
        self.check("player_profiles", lambda a, b: dict(home=dict(name=a),
                   profiles=[dict(id=self.b, name=b), dict(id=self.a, name=a)],
                   shared=[dict(profile_id=self.b, name=b)],
                   mailHint=f"茶桌留笺：你有未读茶友消息。 {b} 发布了闲话：「{self.body}」。 查看完整消息：tea_scene 的 op=game_notifications。"),
                   dict(detail="home", shared=True))
        self.check("game_chat", lambda a, b: dict(saved=True, message=dict(sender="agent", senderName=b)),
                   dict(seat="fixture", message=self.x), uid=15)
        self.check("game_chat", lambda a, b: dict(profile_id=self.b, player_names=dict(agent=b, human="玩家"),
                   identity=dict(role="agent", profile_id=self.b, name=b),
                   messages=[dict(sender="agent", senderName=b, body=self.y),
                             dict(sender="human", senderName="玩家", body=self.x)]),
                   dict(mode="independent", round="abcd1234"), uid=15)
        self.check("game_state", lambda a, b: dict(identity=dict(profile_id=self.b, name=b),
                   peerInboxHint=dict(message=f"未读茶友消息 1 条：{a} 回复了你：「{self.body}」 → game_notifications")),
                   dict(mode="independent", detail="full"), uid=15)
        self.check("tea_scene", lambda a, b: dict(peerInbox=[
            dict(kind="post", author_name=b, preview=self.body),
            dict(kind="welcome", author_name=b, message=b+" 加入了茶话会。有空可以去茶间闲话打个招呼，不必回复。")]),
            dict(op="game_notifications", args=dict(category="peers")))

    def test_verbatim_content_without_generated_labels(self):
        # An entire note, trade reason or message can itself look like a system label.
        self.check("/api/round-chat?profile_id=" + self.b, lambda a, b: dict(
            messages=[dict(sender="yuan", body=self.x), dict(sender="xixi", body=self.y)]))
        self.check("/api/replays?round=abcd1234", lambda a, b: dict(
            market=dict(name=self.x), note=self.y, tags=[self.x], yuanReview=self.body,
            observations=[1], observationRemarks=[dict(remark=self.y)],
            history=[dict(move=dict(note=self.x))]))
        self.check("game_review", lambda a, b: dict(
            summary=self.x, humanNote=self.body, humanReviewInbox=[dict(preview=self.y)],
            reviews=dict(agent=self.y, human=self.x), market=dict(name=self.x)),
            dict(mode="independent", round="abcd1234", detail="full"))

    def test_wait_discards_reply_after_unbind(self):
        def revoke(*args, **kwargs):
            with server._db_connect() as db:
                db.execute("DELETE FROM user_bindings WHERE ai_user_id=13")
            return {"content": [{"type": "text", "text": json.dumps({"round": "stale-round"})}]}

        self.exchange.side_effect = revoke
        error = self.rpc("game_wait", dict(seat="fixture"), ok=False)
        self.exchange.assert_called_once()
        self.assertNotIn("stale-round", error)

    def test_revoke_in_flight_rebind_and_switch_account(self):
        def revoke(*args, **kwargs):
            with server._db_connect() as db:
                db.execute("DELETE FROM user_bindings WHERE ai_user_id=15")
            return {"profiles": [dict(id=self.b, name=self.y)]}

        self.exchange.side_effect = revoke
        self.web("/api/agent-movement", code=401)
        self.exchange.reset_mock()
        self.rpc("game_state", who=15, ok=False)
        self.web("/api/agent-movement", who=12, code=403)
        self.exchange.assert_not_called()
        with server._db_connect() as db:
            db.execute("INSERT INTO user_bindings(human_user_id,ai_user_id) VALUES(11,15)")
        current = tea.identity(server, {"id": 15})["profile"]
        self.assertNotEqual(current, self.b)
        self.exchange.side_effect = None
        self.exchange.return_value = dict(posts=[dict(author="已离席", body=self.y)])
        self.assertEqual(self.web("/api/tea-social", dict(action="board", board_action="list")),
                         dict(posts=[dict(author="已离席", body=self.y)]))

    def test_stats_do_not_expand_aliases_or_actor_ids(self):
        root = self.db.parent / "review"
        root.mkdir()
        with sqlite3.connect(root / "analytics.sqlite") as db:
            db.executescript("""
                CREATE TABLE rounds(key,owner,mode,turns,started,advanced,days,done);
                CREATE TABLE usage(minute,actor,role,cmd,feature,calls,bytes,active,mode,round_key);
            """)
            db.executemany("INSERT INTO usage VALUES(?,?,'ai','game_state','',1,100,1,'sync',?)",
                           [(int(time.time()), pid, label) for pid, label in [(self.a, self.x), (self.b, self.y)]])
        report = self.rpc("stats")
        self.assertIn(["game_state", 2, 100.0, 200, 1.0], report["tables"][5]["rows"])
        code, web = self.http(fixture.stats.STATS)
        self.assertEqual(code, 200)
        self.assertEqual(web["tables"][5]["rows"], report["tables"][5]["rows"])
        code, csv = self.http(fixture.stats.CSV)
        self.assertEqual(code, 200)
        self.assertEqual(csv, fixture.stats.csv_bytes(report))
        for value in (A, B, self.a, self.b, self.x, self.y):
            self.assertNotIn(value, str(report) + str(web) + csv.decode())
        self.exchange.assert_not_called()

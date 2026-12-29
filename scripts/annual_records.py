"""Offline highlights and ranked game evidence. Never expose private source material."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from itertools import groupby
import json
import logging
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import detroit_adapter
from cedar_backend import operations_statistics as stats
from cedar_backend.player_identity import _account_slot_player_id, max_save_slot
from nowhere_adapter import storage as nowhere
from save_locks import save_directory_locks
from scripts.annual_titles import Bond
from cedar_backend.duel_history import _duel_history_outcome
from vendor_cmd_adapter import (ai_life, bar, base, burger, candle, crucible_echoes, delve, fishing,
                                forest, imitator_td, jungle, leek, market, memoria, travel, white_room)

# The module also determines the actual save root. Never call a command, recovery,
# remote service, or the name/binding-based lookup used by spectator pages.
RECORDS = {
    "fishing": (fishing, "fishing_save.json", [("encyclopedia", "图鉴 {} 种"), ("total_casts", "抛竿 {} 次")]),
    "burger": (burger, "save.json", [("reputation", "口碑 {}")]),
    "leek": (leek, "leek_save.json", [("day", "第 {} 天")]),
    "market": (market, "market_save.json", [("fridge", "冰箱里有 {} 件食材")]),
    "travel": (travel, "state.json", [("visited", "到访 {} 处")]),
    "bar": (bar, bar.SELECTION_NAME, [("reputation", "酒吧口碑 {}"), ("turn", "第 {} 回合")]),
    "memoria": (memoria, "progress.json", [("level", "在第 {} 关")]),
    "candle": (base, candle.SAVE_NAME, [("act", "看到第 {} 幕")]),
    "garden_cat": (base, "state.json", [("species", "图鉴 {} 种"), ("money", "存下 {} 金币")]),
    "workkk": (base, "game_state.json", [("day_count", "打工第 {} 天")]),
    "forest": (forest, forest.SAVE_NAME, [("souvenirs", "纪念品 {} 件"), ("total_lines", "开启 {} 条故事线")]),
    "delve": (delve, delve.SAVE_NAME, [("max_depth_m", "最深 {} 米"), ("trip", "第 {} 趟下矿")]),
    "nowhere": (base, nowhere.SAVE_NAME, [("steps", "走过 {} 步"), ("postcards", "明信片 {} 张")]),
    "detroit": (detroit_adapter, detroit_adapter.STATE_NAME, [("endings", "发现 {} 个结局"), ("chapter", "到达第 {} 章")]),
    "jungle": (base, jungle.SAVE_NAME, [("day", "生存第 {} 天")]),
    "arcade": (base, "arcade_save.json", [("chips", "持有 {} 筹码")]),
    "ai_life": (ai_life, ai_life.SAVE_NAME, [("action_count", "行动 {} 次"), ("turn", "第 {} 回合")]),
    "white_room": (white_room, white_room.SAVE_NAME, [("turn", "输入 {} 次")]),
    "crucible_echoes": (crucible_echoes, crucible_echoes.SAVE_NAME, [("turn", "旋转 {} 次")]),
    "imitator_td": (imitator_td, "random_imitator_td_save.json", [("turn", "第 {} 回合")]),
}
# Human Web activity in these games is on a machine's slot. Never infer its owner.
MACHINE_SAVES = {"garden_cat", "forest", "workkk", "detroit", "nowhere", "ai_life"}


def _summary(game, module, path, player, end):
    if game == "candle":
        # The adapter projects only act/finished, without recovering or modifying the save.
        return candle.save_summary(player) or {}
    if game == "memoria":
        level = memoria._saved_level(player)
        if level in memoria.LEVELS:
            file = path.parent / f"level{level}" / memoria.LEVELS[level]["save"]
            if not file.parent.is_symlink() and not file.is_symlink() and file.is_file() and file.stat().st_mtime < end:
                return {"level": int(level)}
        return {}
    if game == "detroit":
        # Local encrypted mapping only. In particular, never reconcile the remote session.
        data = module.save_summary(player)
        # The adapter formats its epoch using localtime. Convert back on the same host.
        if not data or not 0 < datetime.fromisoformat(data["last_active"]).timestamp() < end:
            return {}
        index, count = data.get("chapter_index"), data.get("chapter_count")
        chapter = index + 1 if type(index) is int and type(count) is int and 0 <= index < count else None
        return {"chapter": chapter, "endings": (data.get("ending_progress") or {}).get("discovered")}
    if game == "jungle":
        return jungle.save_summary(player)
    if game == "nowhere":
        # storage.read also writes evidence on corrupt saves. Validate without that side effect.
        files = nowhere.validate(path.read_text(encoding="utf-8"))["files"]
        return {"steps": files["journey.json"].get("walk_step_counter"),
                "postcards": len(files.get("postcards.json", {}).get("items", []))}
    if module is base or game == "delve":
        state = json.loads(path.read_text(encoding="utf-8"))
        if game == "garden_cat":
            entries = state.get("encyclopedia")
            return {"species": len(entries) if isinstance(entries, list) else None, "money": state.get("money")}
        return {key: state.get(key) for key, _ in RECORDS[game][2]}
    return module.save_summary(player) or {}


def _candidate(best, slot, fields, data):
    for priority, (field, label) in enumerate(fields):
        n = data.get(field)
        if type(n) in (int, float) and 0 < n < 10**12:
            value = str(n) if type(n) is int else f"{n:.2f}".rstrip("0").rstrip(".")
            if value != "0":
                item = (-priority, n, -slot, label.format(value))
                return max(best, item) if best else item
    return best


def _snapshot(best):
    if best:
        return f"存档快照 · 槽{-best[2]} · {best[3]}"


def _file(game, uid, end):
    module, filename, fields = RECORDS[game]
    root = nowhere.ROOT if game == "nowhere" else module.SAVE_ROOT / game
    if root.is_symlink() or not root.is_dir():
        return None
    best = None
    for slot in range(1, max_save_slot(game)+1):
        player = _account_slot_player_id(uid, slot)
        directory = root / player
        if not directory.is_dir() or directory.is_symlink():
            continue
        try:
            with save_directory_locks(directory):
                path = directory / filename
                if game == "bar":
                    if path.is_symlink() or (path.exists() and path.stat().st_mtime >= end):
                        continue
                    selected = bar._read_selection(player)
                    if selected is None:
                        choices = [v for v in (bar.FULL, bar.LITE) if bar._save_exists(player, v)]
                        if len(choices) != 1:
                            continue
                        selected = choices[0]
                    path = bar._save_path(player, selected)
                if game == "delve" and not path.exists():
                    path = next((directory / f for f in delve.LEGACY_SAVE_NAMES if (directory / f).exists()), path)
                if path.is_symlink() or not path.is_file():
                    continue
                meta = path.stat()
                if meta.st_mtime >= end or meta.st_size > base.MAX_IMPORT_SAVE_BYTES:
                    continue
                best = _candidate(best, slot, fields, _summary(game, module, path, player, end))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
                OverflowError, base.VendorCmdError, detroit_adapter.DetroitError):
            continue
    return _snapshot(best)


def _sessions(db, owners, start, end, game):
    ids = [uid for uid, ai in owners.items() if ai]
    if not ids:
        return {}
    if game == "wake":
        rows = db.execute("""SELECT owner,max(turn) FROM wake_runs WHERE active=1 AND updated<?
            AND owner IN (SELECT value FROM json_each(?)) AND typeof(turn)='integer' AND turn>0
            GROUP BY owner""", (end, json.dumps([str(i) for i in ids])))
        return {int(owner): f"存档快照 · 单局唤醒 {turn} 次" for owner, turn in rows}
    # Both adapters write Beijing text. Project only the numeric summary, never
    # transfer save_data or any free text from the session to the report job.
    if game == "eco":
        fields = [("species", "存活 {} 种生物"), ("turn", "池塘第 {} 天")]
        projection = """CASE WHEN json_type(save_data,'$.populations')='object' THEN
                          (SELECT count(*) FROM json_each(save_data,'$.populations')
                           WHERE type IN ('integer','real') AND value>=1) END,
                        CASE WHEN json_type(save_data,'$.turn')='integer' THEN json_extract(save_data,'$.turn') END"""
        column = "save_data"
    else:
        fields = [("achievements", "解锁 {} 项成就"), ("runs", "记录 {} 局")]
        projection = """CASE WHEN json_type(meta_data,'$.unlocked_achievements') IN ('object','array')
                          THEN (SELECT count(*) FROM json_each(meta_data,'$.unlocked_achievements')) END,
                        CASE WHEN json_type(meta_data,'$.runs')='integer' THEN json_extract(meta_data,'$.runs') END"""
        column = "meta_data"
    players = {_account_slot_player_id(uid, slot): (uid, slot) for uid in ids for slot in range(1, 6)}
    cutoff = datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S")
    best = {}
    for player, owner, a, b in db.execute(f"""SELECT player_id,user_id,{projection} FROM {game}_sessions
            WHERE player_id IN (SELECT value FROM json_each(?)) AND json_valid({column})
            AND datetime(last_active) IS NOT NULL AND last_active<?""", (json.dumps(list(players)), cutoff)):
        uid, slot = players[player]
        if owner is None or owner == uid:
            best[uid] = _candidate(best.get(uid), slot, fields, {fields[0][0]: a, fields[1][0]: b})
    return {uid: _snapshot(item) for uid, item in best.items() if item}


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def soup_snapshot(db, year, end, owners=None):
    """One cumulative source only. Never carry the first year's counters forward."""
    columns = _columns(db, "players")
    if year != 2026 or not {"ask_count", "game_count", "win_count"} <= columns:
        return {}
    sql = """SELECT user_id,is_ai,sum(ask_count),sum(game_count),sum(win_count)
             FROM players WHERE is_guest=0 AND user_id IS NOT NULL AND is_ai IN (0,1)"""
    args = []
    if "created_at" in columns:
        sql += " AND created_at<?"
        args.append(datetime.fromtimestamp(end, stats.BJ).strftime("%Y-%m-%d %H:%M:%S"))
    if owners is not None:
        sql += " AND user_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(list(owners)))
    return {(uid, ai): dict(asks=asks, solved_games=games, wins=wins, cumulative=True)
            for uid, ai, asks, games, wins in db.execute(sql+" GROUP BY user_id,is_ai", args)
            if all(type(n) is int and n >= 0 for n in (asks, games, wins)) and (asks or games or wins)}


def soup_events(db, owners, start, end):
    """Shared live/backup evidence. Project IDs, dates and counts only."""
    rooms, logs = _columns(db, "rooms"), _columns(db, "game_logs")
    sources = []
    if {"player_id", "type", "created_at"} <= logs:
        sources.append(("game_logs r", "player_id", "created_at",
                        "r.type IN ('ask','guess','hint_accept','hint_reject')", "asks", "sum(r.type='ask')"))
    if ({"id", "created_by", "created_at"} <= rooms and
            {"room_id", "player_id", "type", "content", "created_at"} <= logs):
        # The admin route can create even a finished room with an arbitrary winner.
        # Only normal play emits this fixed marker for the actual creator.
        normal = """rooms r JOIN (SELECT room_id,player_id,min(created_at) AS opened FROM game_logs
                    WHERE type='system' AND content='游戏开始' AND created_at<:end
                    GROUP BY room_id,player_id) g
                    ON g.room_id=r.id AND g.player_id=r.created_by AND g.opened>=r.created_at"""
        sources.append((normal, "created_by", "created_at", "1", None, "0"))
        if {"status", "winner_id", "finished_at"} <= rooms:
            sources.append((normal, "winner_id", "finished_at", "r.status='finished'", "wins", "count(*)"))
    bounds = [datetime.fromtimestamp(t, stats.BJ).strftime("%Y-%m-%d %H:%M:%S") for t in (start, end)]
    args = dict(owners=json.dumps(list(owners)), start=bounds[0], end=bounds[1])
    for source, link, stamp, condition, key, aggregate in sources:
        for pid, uid, ai, at, n in db.execute(f"""SELECT p.id,p.user_id,p.is_ai,r.{stamp},{aggregate}
                FROM {source} JOIN players p ON p.id=r.{link}
                WHERE p.is_guest=0 AND p.user_id IN (SELECT value FROM json_each(:owners)) AND {condition}
                AND r.{stamp}>=:start AND r.{stamp}<:end GROUP BY p.id,r.{stamp}""", args):
            if owners.get(uid) != ai:
                continue
            epoch = _instant(at, naive_zone=stats.BJ)
            if epoch is not None and start <= epoch < end:
                yield pid, uid, epoch, key, n


def _soup(db, owners, start, end, mark):
    results = defaultdict(Counter)
    for _, uid, epoch, key, n in soup_events(db, owners, start, end):
        if n:
            results[uid][key] += n
        mark(uid, "turtle_soup", epoch)
    return results


def _instant(value, *, naive_zone=None):
    # Python 3.10 does not accept a trailing Z. Keep fractional seconds at year edges.
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if moment.tzinfo is None and naive_zone is not None and len(value) >= 19:
                moment = moment.replace(tzinfo=naive_zone)
            if moment.tzinfo is not None:
                return moment.timestamp()
        except (ValueError, OverflowError):
            pass
    return None


def bindings(accounts, owners, end):
    """One pass over current, unambiguous bindings. Old schemas lack a reliable start."""
    result = {}
    with closing(stats.read_only(accounts)) as db:
        if not {"id", "human_user_id", "ai_user_id", "created_at"} <= _columns(db, "user_bindings"):
            return result
        if "deletion_requested_at_epoch" not in _columns(db, "toy_users"):
            return result
        for bid, h, ai, raw in db.execute("""
                SELECT b.id,h.id,a.id,b.created_at FROM user_bindings b
                JOIN toy_users h ON h.id=b.human_user_id AND h.is_ai=0
                JOIN toy_users a ON a.id=b.ai_user_id AND a.is_ai=1
                WHERE h.deleted_at IS NULL AND a.deleted_at IS NULL
                AND h.deletion_requested_at_epoch IS NULL AND a.deletion_requested_at_epoch IS NULL
                AND b.ai_user_id NOT IN (SELECT ai_user_id FROM user_bindings
                    WHERE ai_user_id IS NOT NULL GROUP BY ai_user_id HAVING count(*) > 1)
                AND b.human_user_id IN (SELECT value FROM json_each(?))""",
                (json.dumps([uid for uid, machine in owners.items() if not machine]),)):
            if owners.get(ai) != 1 or type(bid) is not int or bid <= 0:
                continue
            since = _instant(raw, naive_zone=stats.BJ)
            if since is not None and since < end:
                result[h, ai] = Bond(f"{bid}|{h}|{ai}|{raw}", since)
    return result


def tea_days(accounts, owners, start, end, mark, *, runtime, review):
    """Explicit sources only. Actor identifies the caller, never the household save."""
    import kline_tea
    from cedar_backend.errors import _McpError

    if review:
        # Private worker actors use a different namespace. Reuse the actual
        # gate for each member of the already locked, small annual preview.
        gate = kline_tea.preview
        settings = gate.config()
        if runtime is not None or not settings or owners.get(settings[0]) != 0:
            return
        server = SimpleNamespace(TURTLE_DB_PATH=accounts, _read_only_connect=stats.read_only)
        path = gate.RUNTIME / "review" / "analytics.sqlite"
        actors = {}
        for uid, ai in owners.items():
            try:
                who = gate.roster(server, uid, allow_authors=False)
            except _McpError:
                continue
            if who["role"] == ("ai" if ai else "human"):
                actors[who["actor"], who["role"]] = uid
        if gate.config() != settings:
            raise ValueError("茶话会私测授权已变化")
    else:
        if runtime is None or os.getenv("KLINE_TEA_MODE") in ("review", "preview"):
            return
        root = Path(runtime)
        if not root.is_absolute() or root.is_relative_to(kline_tea.preview.RUNTIME):
            raise ValueError("须指定茶话会正式运行根的绝对路径")
        path = root / "production" / "analytics.sqlite"
        actors = {(kline_tea.actor_key(uid), "ai" if ai else "human"): uid for uid, ai in owners.items()}
    try:
        if not actors or path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise OSError
        _tea_usage(path, actors, start, end, mark)
        if review and gate.config() != settings:
            raise ValueError("茶话会私测授权已变化")
    except (OSError, sqlite3.Error):
        logging.warning("年报茶话会独立来源不可用，保留通用采集")


def _tea_usage(path, actors, start, end, mark):
    # Minutes are floored Unix seconds. An incomplete final minute could
    # contain actions beyond the preview cutoff. Keep only the last proof/day.
    with closing(stats.read_only(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if {"cmd", "feature"} <= _columns(db, "usage"):
            from kline_tea.stats import activity_source
            source = activity_source(db)
        else:
            source = "SELECT actor,role,minute AS first_minute,minute AS last_minute FROM usage WHERE active=1"
        rows = db.execute(f"""
                WITH signals AS ({source}), activity AS (
                    SELECT actor,role,first_minute AS minute FROM signals
                    UNION ALL SELECT actor,role,last_minute FROM signals WHERE last_minute!=first_minute)
                SELECT actor,role,max(minute) FROM activity
                WHERE typeof(minute)='integer' AND minute%60=0
                  AND minute>=? AND minute<=? AND role IN ('human','ai')
                GROUP BY actor,role,(minute+28800)/86400""", (start, end-60))
        for actor, role, minute in rows:
            uid = actors.get((actor, role))
            if uid is not None:
                mark(uid, "kline_tea", minute)


def _puzzles(db, owners, start, end, mark):
    # Only authenticated AI draw/open inserts a row. A human reveal never does.
    # Both timestamps use SQLite CURRENT_TIMESTAMP (UTC), not local save times.
    columns = _columns(db, "puzzle_box_progress")
    ids = [uid for uid, ai in owners.items() if ai]
    if not ids or not {"ai_user_id", "status", "solved_at"} <= columns:
        return {}
    opened = "opened_at" if "opened_at" in columns else "NULL"
    counts = Counter()
    for uid, first, solved in db.execute(f"""SELECT ai_user_id,{opened},
            CASE WHEN status='solved' THEN solved_at END FROM puzzle_box_progress
            WHERE ai_user_id IN (SELECT value FROM json_each(?)) AND status IN ('opened','solved')""",
            (json.dumps(ids),)):
        for is_solve, stamp in ((False, first), (True, solved)):
            epoch = _instant(stamp, naive_zone=timezone.utc)
            if epoch is not None and start <= epoch < end:
                mark(uid, "puzzle_box", epoch)
                if is_solve:
                    counts[uid] += 1
    return counts


def _talks(db, owners, start, end, mark, *, awards=None):
    columns = _columns(db, "deeptalk_rounds")
    counts = Counter()
    if not {"human_id", "ai_id"} <= columns:
        return counts
    # One row per round, no answers, drafts, update times or question snapshots.
    fields = ("topic_id", "sharing_mode", "created_at", "human_submitted", "ai_submitted")
    projection = ",".join(k if k in columns else "NULL" for k in fields)
    identity = "id" if "id" in columns else "rowid"
    ids = json.dumps(list(owners))
    rows = db.execute(f"""SELECT {identity},human_id,ai_id,{projection} FROM deeptalk_rounds
                          WHERE human_id IN (SELECT value FROM json_each(?))
                             OR ai_id IN (SELECT value FROM json_each(?)) ORDER BY 1""", (ids, ids))
    for rid, group in groupby(rows, key=lambda row: row[0]):
        _, h, a, topic, mode, created, hs, ais = next(group)
        if rid in (None, "") or next(group, None) is not None:
            continue  # Conflicting duplicate round IDs are not proof.
        opened = _instant(created)
        if owners.get(h) == 0 and opened is not None and start <= opened < end:
            mark(h, "deeptalk", opened)  # Existing activity chart only.
        stamps = (_instant(hs), _instant(ais) if mode == "single_ai" else None)
        for role, (uid, stamp) in enumerate(zip((h, a), stamps)):
            if owners.get(uid) == role and stamp is not None and start <= stamp < end:
                counts[uid] += 1
                mark(uid, "deeptalk", stamp)
                if awards:
                    awards.submitted(uid, stamp, topic)
        bond = awards.bonds.get((h, a)) if awards else None
        if bond and all(t is not None and max(start, bond.since) <= t < end for t in stamps):
            bond.talks += 1
            bond.topics.add(topic)
    return counts


DUEL_NAMES = {
    "tictactoe": "井字棋", "gomoku": "五子棋", "othello": "黑白棋", "connect4": "四子连珠",
    "dots_boxes": "点格棋", "jungle": "斗兽棋", "xiangqi": "象棋", "checkers": "西洋跳棋",
    "banqi": "翻翻棋", "chess": "国际象棋", "junqi": "军棋", "go": "围棋",
    "aeroplane_chess": "飞行棋", "chinese_checkers": "中国跳棋", "liars_dice": "吹牛骰子", "liars_bar": "骗子酒馆",
    "yahtzee": "快艇骰子", "uno": "优诺牌", "blackjack": "21点", "train_cards": "开火车",
    "doudizhu": "斗地主", "guandan": "掼蛋", "gandengyan": "干瞪眼", "zhajinhua": "炸金花",
    "texas_holdem": "德州扑克", "mahjong": "麻将", "ka_wu_xing": "襄阳卡五星", "four_color_qunhu": "四色牌·群胡",
    "four_color_tenhu": "四色牌·十胡", "four_color_jiuzhi": "四色牌·九支十仔", "gem_merchant": "宝石商人", "monopoly": "大富翁",
    "monopoly_plus": "大富翁·改", "bomb_plane": "炸飞机", "rummikub": "拉密", "carcassonne": "卡卡颂",
}


def _duel(db, owners, start, end, mark, *, awards=None):
    # Real room IDs never contain 0 (desktop/KWX demo IDs do). Room timestamps
    # are ISO UTC with offset. Recovered achievement rows must not double count
    # or overrule a live room, including a room that was later archived.
    # CAST keeps player_id out of the (room_id,player_id) index probe. Otherwise
    # SQLite can try every candidate account in every room instead of its seats.
    ids = json.dumps([str(uid) for uid in owners])
    totals, wins, modes = Counter(), Counter(), defaultdict(Counter)
    queries = [
        """SELECT r.room_id,{created},p.join_status,{mode},r.terminal_at,p.player_id,p.role,p.participant_kind,
            r.winner_player_id, r.result_json, {seat_count}, {legacy}
            FROM rooms r JOIN room_participants p USING(room_id)
            WHERE r.status='finished' AND p.join_status IN ('joined','left')""",
        """SELECT r.room_id,NULL,NULL,{mode},r.terminal_at,p.player_id,p.subject_type,p.participant_kind,p.outcome,NULL,NULL,NULL
            FROM achievement_matches r JOIN achievement_match_participants p USING(room_id)
            WHERE r.normal_outcome=1 AND p.subject_id=p.player_id
            """,
    ]
    for table, query in zip(("rooms", "achievement_matches"), queries):
        columns = _columns(db, table)
        if not columns:
            continue
        if table == "achievement_matches" and _columns(db, "rooms"):
            query += " AND NOT EXISTS (SELECT 1 FROM rooms WHERE room_id=r.room_id)"
        mode = "r.game_type" if "game_type" in columns else "NULL"
        # Achievement timestamps prove a finish, not when the original room opened.
        created = "r.created_at" if awards and table == "rooms" and "created_at" in columns else "NULL"
        # Count all seats before filtering by this roster. Two visible accounts
        # can otherwise be teammates or be playing against an invisible NPC.
        seat_count = ("(SELECT count(*) FROM room_participants q WHERE q.room_id=r.room_id)"
                      if created != "NULL" and awards.bonds else "NULL")
        query = query.format(mode=mode, created=created, seat_count=seat_count,
                             legacy="r.winner" if "winner" in columns else "NULL")
        try:
            rows = db.execute(query + """ AND r.terminal_reason='game_result' AND instr(r.room_id,'0')=0
                AND CAST(p.player_id AS TEXT) IN (SELECT value FROM json_each(?))
                AND r.terminal_at IS NOT NULL ORDER BY r.room_id""", (ids,))
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                continue
            raise
        for room, seats in groupby(rows, key=lambda r: r[0]):
            participants = {}
            exited = False
            outcomes = {}
            for _, opened, status, mode, at, player, role, kind, winner, raw, size, legacy in seats:
                exited |= status == "left"
                epoch = _instant(at)
                if epoch is None or not start <= epoch < end:
                    continue
                uid = int(player)
                expected = ("ai", "bound_machine") if owners[uid] else ("human", "human")
                if (role, kind) != expected or uid in participants:
                    continue
                participants[uid] = role
                if table == "rooms":
                    try:
                        result = json.loads(raw) if raw else {}
                    except (TypeError, ValueError, RecursionError):
                        result = {}
                    outcomes[uid] = _duel_history_outcome(
                        dict(winner_player_id=winner, winner=legacy),
                        result if isinstance(result, dict) else {}, str(player), role)
                else:
                    outcomes[uid] = winner
                totals[uid] += 1
                wins[uid] += int(outcomes[uid] == "win")
                mark(uid, "duel", epoch)
                if mode:
                    modes[uid][mode] += 1
            if awards and participants and not exited and opened:
                first = _instant(opened)
                if first is not None and first <= epoch:
                    # Dealer games and team modes cannot establish a head-to-head result.
                    direct = size == 2 and mode in DUEL_NAMES and mode not in (
                        "blackjack", "guandan", "doudizhu")
                    victor = None
                    if direct and set(outcomes.values()) == {"win", "loss"}:
                        victor = next(uid for uid in outcomes if outcomes[uid] == "win")
                    awards.duel(first, epoch, participants, opponents=direct, winner=victor)
    results = {}
    for uid, n in totals.items():
        item = results[uid] = dict(finished=n, wins=wins[uid])
        kinds = modes[uid]
        if sum(kinds.values()) == n:
            item["variants"] = len(kinds)
            best = min(kinds, key=lambda k: (-kinds[k], k))
            if best in DUEL_NAMES:
                item.update(top=DUEL_NAMES[best], top_count=kinds[best])
                if sum(n == kinds[best] for n in kinds.values()) > 1:
                    item["tied"] = True
    return results


def highlights(owners, start, end, mark, *, accounts, sessions, duel, awards=None):
    # Independent batch passes, even for players without a single activity bucket.
    result = defaultdict(dict)
    for path, reader, key in ((accounts, _soup, "soup"), (sessions, _talks, "submissions"),
                              (sessions, _puzzles, "solved"), (duel, _duel, "duel")):
        if not path or not Path(path).is_file():
            continue
        try:
            with closing(stats.read_only(path)) as db:
                db.execute("BEGIN")
                extra = {"awards": awards} if reader in (_duel, _talks) else {}
                for uid, value in reader(db, owners, start, end, mark, **extra).items():
                    result[uid][key] = value
        except (OSError, sqlite3.Error):
            logging.warning("年报 %s 高光数据源不可用", key)
    return result


def _tarot(db, owners, start, end):
    # Creation AND last update must fall in the year. No timestamp on draw receipts.
    rows = db.execute("""SELECT human_user_id,count(*) FROM tarot_sessions s
        WHERE human_user_id IN (SELECT value FROM json_each(?)) AND created_at>=? AND updated_at<?
        AND EXISTS (SELECT 1 FROM tarot_receipts r WHERE r.session_id=s.id AND r.kind='draw')
        GROUP BY human_user_id""", (json.dumps([u for u in owners if not owners[u]]), start, end))
    return {uid: f"年内留存 · 抽牌 {n} 次" for uid, n in rows}


def collect(targets, start, end, *, sessions, tarot):
    """targets[game][uid] contains only owners needing a record for this game and their role."""
    results = defaultdict(dict)
    for game, owners in targets.items():
        if game in RECORDS:
            for uid, ai in owners.items():
                if ai or game not in MACHINE_SAVES:
                    detail = _file(game, uid, end)
                    if detail:
                        results[game][uid] = detail
            continue
        if game in ("eco", "ciyuwu", "wake"):
            path, reader = sessions, _sessions
        elif game == "tarot":
            path, reader = tarot, _tarot
        else:
            continue
        if path is None or not Path(path).is_file():
            continue
        try:
            with closing(stats.read_only(path)) as db:
                db.execute("BEGIN")
                if reader is _sessions:
                    results[game] = reader(db, owners, start, end, game)
                else:
                    results[game] = reader(db, owners, start, end)
        except (sqlite3.Error, OSError):
            logging.warning("年报 %s 数据源不可用，仅展示游玩日", game)
    return results

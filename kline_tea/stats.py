"""Read-only projections shared by the author page, CSV and MCP."""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
import io
import sqlite3
import time

from cedar_backend import author_stats_http
from . import GAME, PAGE as BASE, preview, runtime

PAGE = BASE + "author-stats"
ASSETS = {PAGE: ("kline_tea/stats.html", "text/html"),
          PAGE + "/compat.js": ("kline_tea/compat.js", "text/javascript"),
          PAGE + "/app.js": ("kline_tea/stats.js", "text/javascript")}
ACCESS, STATS, CSV, FEEDBACK = (PAGE + "/" + x for x in ("access", "stats", "csv", "feedback"))
WINDOWS = {"1h": 3600, "24h": 86400, "7d": 604800, "14d": 1209600, "30d": 2592000, "all": None}
BJ = timezone(timedelta(hours=8))
MODES = {"human_solo": "自己玩", "agent_solo": "小机玩", "sync": "一起翻", "independent": "结算见"}
FEATURES = {"review": "复盘", "training": "成绩单", "notes": "个人笔记", "gallery": "图鉴"}
PLAY_TRENDS = ("active", "first", "started", "done", "completion")
CALL_TRENDS = ("calls", "bytes", "bytes_per_call")
MAX_TREND_DAYS = 366
SMALL = "—"
MISSING = "— 表示无数据或样本不足。"


def since(period, now):
    return now - WINDOWS[period] if WINDOWS[period] else 0


def report_start(period, now):
    # Guestbook pagination still uses the rolling since() above.
    if period in ("7d", "14d", "30d"):
        today = datetime.fromtimestamp(now, BJ).date()
        first = today - timedelta(days=int(period[:-1]) - 1)
        return int(datetime.combine(first, datetime.min.time(), BJ).timestamp())
    return since(period, now)


def ratio(n, d):
    return f"{100*n/d:.1f}%" if d else None


def group(label, columns, rows, note):
    return dict(title=label, columns=columns.split(), rows=rows, note=note)


def activity_source(db):
    # Old workers stored page traffic in usage. Only actual play and feature
    # signals qualify, both for the selected period and for first-ever play.
    source = """
        SELECT minute AS first_minute, minute AS last_minute, actor, role,
               CASE WHEN cmd='web.tea-notes' THEN 'notes' ELSE feature END AS feature,
               role='ai' AND cmd='game_move' AS agent_move
        FROM usage WHERE active=1 AND (
            (role='ai' AND cmd NOT GLOB 'web.*') OR
            (role='human' AND cmd IN ('web.new','web.restart','web.move','web.change-mode',
              'web.change-length','web.review','web.training','web.notes','web.tea-notes','web.gallery')))"""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_activity'").fetchone():
        source += """
            UNION ALL SELECT first_minute, last_minute, actor, 'human', feature, 0 FROM web_activity"""
    return source


def player_activity(db, source, begin, now, *, need_first=True):
    active = defaultdict(set)
    # A returning player may have started long before the selected window.
    first = dict(db.execute(f"""
        SELECT actor,min(first_minute) FROM ({source}) WHERE first_minute<=? GROUP BY actor""", (now,))) if need_first else {}
    features = defaultdict(set)
    by_role = defaultdict(set)
    for stamp, actor, role, feature, agent_move in db.execute(f"""
            SELECT min(first_minute),actor,role,feature,max(agent_move) FROM ({source})
            WHERE last_minute>=? AND first_minute<=?
            GROUP BY (first_minute+28800)/86400,actor,role,feature""", (begin, now)):
        day = datetime.fromtimestamp(stamp, BJ).date()
        active[day, role].add(actor)
        by_role[role].add(actor)
        if feature in FEATURES or (agent_move and feature in ("move_plain", "move_follow")):
            features[feature].add(actor)
    return active, first, features, by_role


def round_counts(db, start, now, *, daily=False):
    # One row per round key, including shared games. Attribute completion to
    # the opening day, with the same end-of-report cutoff as the summary.
    dimensions = "(started+28800)/86400" if daily else "mode,turns"
    return db.execute(f"""SELECT {dimensions},count(*),sum(done=1 AND advanced<=?) FROM rounds
                          WHERE started BETWEEN ? AND ? GROUP BY {dimensions}""", (now, start, now))


def aggregate(db, period, now, mode="all", start=None, *, web=False, observed_at=None):
    if start is None:
        start = report_start(period, now)
    begin = start - start % 60
    # "now" caps the report. Only return visits can look past that boundary.
    if observed_at is None:
        observed_at = now
    observation_day = datetime.fromtimestamp(observed_at, BJ).date()
    source = activity_source(db)
    active, first, features, by_role = player_activity(db, source, begin, now)
    # Only completed Beijing days after the selection can add return visits.
    # Keep those visits separate from the selected players and features.
    observation_end = int(datetime.combine(observation_day, datetime.min.time(), BJ).timestamp()) - 1
    visit_end = min(now + 7*86400, observation_end)
    visits = active.copy()
    if active and now < visit_end:
        for stamp, actor, role in db.execute(f"""
                SELECT min(first_minute),actor,role FROM ({source})
                WHERE first_minute>? AND first_minute<=?
                GROUP BY (first_minute+28800)/86400,actor,role""", (now, visit_end)):
            if actor in by_role[role]:
                visits[datetime.fromtimestamp(stamp, BJ).date(), role].add(actor)
    users = by_role["human"] | by_role["ai"]
    newcomers = {actor for actor in users if first[actor] >= begin}
    today = datetime.fromtimestamp(now, BJ).date()
    oldest = datetime.fromtimestamp(start, BJ).date()
    # Only enumerate observed dates for unbounded / very long ranges.
    if period == "all" or (today - oldest).days > 366:
        dates = sorted({day for day, _ in active}, reverse=True)
    else:
        dates = (today - timedelta(days=n) for n in range((today - oldest).days + 1))
    # Retain the daily API rows for existing callers only. The page and export use the cohort summary.
    daily = []
    eligible = defaultdict(set)
    returned = defaultdict(set)
    for day in dates:
        row = [day.isoformat()]
        for role in ("human", "ai"):
            cohort = active.get((day, role), set())
            new = sum(x in newcomers and datetime.fromtimestamp(first[x], BJ).date() == day for x in cohort)
            row.extend([len(cohort), new])
            for offset in (1, 7):
                later = day + timedelta(days=offset)
                if not cohort or later >= observation_day:
                    row.append(None)
                    continue
                # Union the eligible accounts and the matching pairs separately.
                # An account may return on several pairs, or only on a later pair.
                matches = cohort.intersection(visits.get((later, role), ()))
                eligible[role, offset].update(cohort)
                returned[role, offset].update(matches)
                row.append(SMALL if len(cohort) == 1 else
                           f"{len(matches)} / {ratio(len(matches), len(cohort))}")
        daily.append(row)
    tables = [group("每日游玩", "日期 人类 首玩 次日 7日 小机 首玩 次日 7日", daily,
                    "按日去重，回访显示人数和比例。")]
    # On completed rounds the last advance is the finishing move.
    rounds = round_counts(db, start, now).fetchall()
    total = sum(x[2] for x in rounds)
    done_total = sum(x[3] for x in rounds)
    summary = dict(active=len(users), first=len(newcomers), started=total, done=done_total,
                   completion=ratio(done_total, total),
                   note="新增按历史首次游玩。期内活跃的次日或第7日可跨期，观察日结束后才计入。账号去重，任一次回访即算。")
    for role in ("human", "ai"):
        summary[role] = dict(active=len(by_role[role]), first=len(by_role[role] & newcomers))
    for offset, key in ((1, "next_day"), (7, "day7")):
        for role in ("human", "ai"):
            eligible["all", offset].update(eligible[role, offset])
            returned["all", offset].update(returned[role, offset])
        for role, counts in (("human", summary["human"]), ("ai", summary["ai"]), ("all", summary)):
            n, d = len(returned[role, offset]), len(eligible[role, offset])
            counts[key] = dict(eligible=d, returned=n if d >= 2 else None,
                               rate=ratio(n, d) if d >= 2 else None)
    lengths = sorted({15, 20, 30, 40} | {r[1] for r in rounds})
    for index, heading, labels in [(0, "玩法", MODES), (1, "局长", {x: f"{x} 日" for x in lengths})]:
        rows = []
        for key, name in labels.items():
            selected = [x for x in rounds if x[index] == key]
            count = sum(x[2] for x in selected)
            done = sum(x[3] for x in selected)
            rows.append([name, count, ratio(count, total), done, ratio(done, count)])
        tables.append(group("按" + heading, heading+" 开局 占比 完局 完成率", rows,
                            "按期内开局统计。"))
    stale = dict()
    for turns, days, count, owners in db.execute("""
            SELECT turns,days,count(*),count(DISTINCT owner) FROM rounds
            WHERE done=0 AND advanced BETWEEN ? AND ? GROUP BY turns,days ORDER BY turns,days""",
            (start-604800, now-604800)):
        if owners >= 2:
            stale[turns, days] = count
        else:
            stale[turns, SMALL] = SMALL
    tables.append(group("连续 7 天未推进", "局长 已走天数 未完成局数",
                        [[k, d, v] for (k, d), v in stale.items()],
                        "期内满 7 天，至今未推进。双人按共同进度。"))
    rows = [[label, len(features[k]), ratio(len(features[k]), len(users))] for k, label in FEATURES.items()]
    # Unmarked historical moves still count as activity, never as observed non-use.
    followers = features["move_follow"]
    movers = len(features["move_plain"] | followers)
    rows.append(["连续委托", len(followers) if movers else None, ratio(len(followers), movers)])
    base = f"（{movers} 人）" if movers else ""
    tables.append(group(f"功能使用情况（活跃玩家 {len(users)} 人）", "功能 使用人数 使用率", rows,
                        f"连续委托以期内成功落子的小机{base}为分母，自新版上线起算。其他功能按活跃账号计算。"))
    calls, commands = communication(db, begin, now, mode, web=web)
    data = dict(range=period, mode=mode, summary=summary, communication=calls,
                missing=MISSING, tables=tables + commands)
    if period in ("7d", "14d", "30d"):
        data.update(start_date=oldest.isoformat(), end_date=today.isoformat())
    return data


def filters(body):
    if not isinstance(body, dict) or body.keys() - {"range", "mode", "start_date", "end_date"}:
        raise ValueError("筛选参数无效")
    period = body.get("range", "custom" if "start_date" in body or "end_date" in body else "7d")
    mode = body.get("mode", "all")
    if not isinstance(mode, str) or mode not in (*MODES, "all"):
        raise ValueError("请选择有效玩法")
    if period == "custom":
        try:
            dates = [date.fromisoformat(body[key]) for key in ("start_date", "end_date")]
            if any(day.isoformat() != body[key] for day, key in zip(dates, ("start_date", "end_date"))):
                raise ValueError()
            if dates[0] > dates[1]:
                raise ValueError()
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("请填写有效的起止日期，开始日期不能晚于结束日期") from None
        start, end = (int(datetime.combine(d, datetime.min.time(), BJ).timestamp()) for d in dates)
        return period, mode, (start, end + 86400)
    if not isinstance(period, str) or period not in WINDOWS or body.keys() - {"range", "mode"}:
        raise ValueError("统计时段无效")
    return period, mode, None


def communication_source(begin, now, mode):
    # The denominator is the union of addressed rounds across commands, not
    # starts, caller count, or a sum of per-command round counts.
    placeholders = ",".join("?" for _ in MODES)
    source = f"""
        WITH tools AS (
          SELECT minute,cmd,actor,calls,bytes,
                 CASE WHEN mode IN ({placeholders}) THEN nullif(round_key,'') END AS game
          FROM usage WHERE role='ai' AND cmd NOT GLOB 'web.*' AND minute BETWEEN ? AND ?
          {"AND mode=?" if mode != "all" else ""}
        )"""
    args = [*MODES, begin, now]
    if mode != "all":
        args.append(mode)
    return source, args


def byte_stats(count, size):
    if not count:
        return None, None
    return round(size / count, 1), size


def communication(db, begin, now, mode, *, web=False):
    source, args = communication_source(begin, now, mode)
    calls, addressed, players, rounds, size = db.execute(source + """
        SELECT coalesce(sum(calls),0),sum(CASE WHEN game IS NOT NULL THEN calls ELSE 0 END),
               count(DISTINCT CASE WHEN game IS NOT NULL THEN actor END),count(DISTINCT game),
               sum(bytes)
        FROM tools""", args).fetchone()

    def per_round(count, people):
        if not count or not rounds:
            return None
        return round(count / rounds, 2) if people >= 2 and rounds >= 2 else SMALL

    average, cumulative = byte_stats(calls, size)
    totals = dict(calls=calls, addressed=addressed or 0, rounds=rounds, per_round=per_round(addressed, players),
                  bytes_per_call=average, bytes=cumulative)
    rows = []
    tool_rounds = {}
    for cmd, count, size, assigned, actors, games in db.execute(source + """
            SELECT cmd,sum(calls),sum(bytes),
                   sum(CASE WHEN game IS NOT NULL THEN calls ELSE 0 END),
                   count(DISTINCT CASE WHEN game IS NOT NULL THEN actor END),count(DISTINCT game)
            FROM tools GROUP BY cmd ORDER BY 2 DESC,cmd""", args):
        rows.append([cmd, count, *byte_stats(count, size), per_round(assigned, actors)])
        tool_rounds[cmd] = games
    table = group("小机 MCP 通信", "工具 调用次数 每次返回字节 累计返回字节 每局调用次数", rows,
                  "每局调用次数仅计有对局的调用，统一除以筛选范围内的去重局数。返回文本按 UTF-8 计。")
    # Keep the existing positional tool rows intact.
    table["rounds_by_tool"] = tool_rounds
    if web:
        table["summary"] = dict(calls=calls, rounds=rounds, per_round=totals["per_round"])
    return totals, [table]


def daily_trend(db, metric, period, mode, start, now, end):
    # A start date and contiguous arrays avoid repeating dates/keys per point.
    oldest = datetime.fromtimestamp(start, BJ).date()
    last = datetime.fromtimestamp(end, BJ).date()
    begin = start - start % 60
    people = metric in ("active", "first")
    values = {key: {} for key in (("human", "ai") if people else (metric,))}
    limit_error = f"按日趋势最多 {MAX_TREND_DAYS} 天，请缩短日期范围"
    if period != "all" and (last - oldest).days >= MAX_TREND_DAYS:
        raise ValueError(limit_error)
    epoch = date(1970, 1, 1)
    if people:
        active, first, _, _ = player_activity(db, activity_source(db), begin, now, need_first=metric == "first")
        for (day, role), actors in active.items():
            values[role][day] = (len(actors) if metric == "active" else
                                 sum(first[a] >= begin and datetime.fromtimestamp(first[a], BJ).date() == day
                                     for a in actors))
    elif metric in CALL_TRENDS:
        source, args = communication_source(begin, now, mode)
        for day, calls, size in db.execute(source + """
                SELECT (minute+28800)/86400,sum(calls),sum(bytes) FROM tools GROUP BY 1""", args):
            values[metric][epoch + timedelta(days=day)] = {
                "calls": calls, "bytes": size, "bytes_per_call": byte_stats(calls, size)[0]}[metric]
    else:
        for day, started, done in round_counts(db, start, now, daily=True):
            values[metric][epoch + timedelta(days=day)] = {
                "started": started, "done": done, "completion": ratio(done, started)}[metric]
    if period == "all":
        oldest = min((day for series in values.values() for day in series), default=last)
    length = (last - oldest).days + 1
    if length > MAX_TREND_DAYS:
        raise ValueError(limit_error)
    empty = None if metric in ("completion", "bytes_per_call") else 0
    days = [oldest + timedelta(days=i) for i in range(length)]
    return dict(trend=metric, mode=mode, start_date=oldest.isoformat(), end_date=last.isoformat(),
                series={key: [series.get(d, empty) for d in days] for key, series in values.items()})


def read(server, params, *, web=False, authenticated_id=None):
    metric = None
    if isinstance(params, dict) and "trend" in params:
        params = params.copy()
        metric = params.pop("trend")
        if metric not in PLAY_TRENDS + CALL_TRENDS:
            raise ValueError("请选择有效趋势指标")
    period, mode, bounds = filters(params)
    with report_db(server) as db:
        observed_at = now = int(time.time())
        if bounds:
            start, end = bounds
            # Do not manufacture active days beyond the current date.
            now = min(now, end-1)
        else:
            start = report_start(period, now)
        if metric:
            data = daily_trend(db, metric, period, mode, start, now, end-1 if bounds else now)
        else:
            data = aggregate(db, period, now, mode, start, web=web, observed_at=observed_at)
            if bounds:
                data.update(start_date=params["start_date"], end_date=params["end_date"])
    # A large report can outlive an invitation. Check before returning any rows or CSV.
    if preview.selected() and not server._can_view_game_stats(GAME, authenticated_id):
        raise preview.denied()
    return data


def report_db(server):
    root, mode = runtime()
    file = root / mode / "analytics.sqlite"
    db = server._read_only_connect(file)
    try:
        db.execute("BEGIN")
        return closing(db)
    except sqlite3.Error:
        db.close()
        raise


def _summary_tables(data, *, compact=False):
    """The same row order and units for CSV and the MCP table projection."""
    summary = data["summary"]
    players = []
    for label, counts in (("人类", summary["human"]), ("小机", summary["ai"]), ("合计", summary)):
        players.append([label, counts["active"], counts["first"],
                        counts["next_day"]["rate"], counts["day7"]["rate"]])
    yield ("玩家统计", ["身份", "活跃人数", "新增人数", "次日回访率", "第7日回访率"],
           players, [summary["note"], data["missing"]])
    rounds = [[summary["started"], summary["done"], summary["completion"]]]
    yield "对局统计", ["开局数", "完局数", "对局完成率"], rounds, []

    _, modes, lengths, stalled, features, tools = data["tables"]
    for table in (modes, lengths):
        # Like playPanels, omit unused categories but keep zeroes in populated rows.
        rows = table["rows"]
        if compact:
            rows = [row for row in rows if row[1]]
        yield table["title"], table["columns"], rows, [table["note"]]
    columns = stalled["columns"]
    if compact:
        columns = ["局长（天）", *columns[1:]]
    yield stalled["title"], columns, stalled["rows"], [stalled["note"]]
    title = "功能使用情况" if compact else features["title"]
    yield title, features["columns"], features["rows"], [features["note"]]

    calls = data["communication"]
    rows = [["合计", calls["calls"], calls["rounds"], calls["per_round"], calls["bytes_per_call"], calls["bytes"]]]
    for cmd, count, average, size, per_round in tools["rows"]:
        rows.append([cmd, count, tools["rounds_by_tool"][cmd], per_round, average, size])
    title = tools["title"] + ("（UTF-8）" if compact else "")
    yield (title, ["工具", "调用次数", "涉及局数", "每局调用次数", "每次返回字节", "累计返回字节"],
           rows, [tools["note"]])


def _visible_rows(rows):
    return [[SMALL if value is None else value for value in row] for row in rows]


def mcp_report(data):
    if "trend" in data:
        return data
    period = [data["start_date"], data["end_date"]] if "start_date" in data else data["range"]
    report = {"北京时间": period, "通信玩法": MODES.get(data["mode"], "全部玩法"), SMALL: "无数据或样本不足"}
    for title, columns, rows, notes in _summary_tables(data, compact=True):
        report[title] = [columns, *_visible_rows(rows)] if rows else []
        if title == "功能使用情况":
            report["使用率口径"] = notes[0]
    return report


def csv_bytes(data):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["北京时间", data.get("start_date", data["range"]), data.get("end_date", ""),
                     "通信玩法", MODES.get(data["mode"], "全部玩法")])
    for title, columns, rows, notes in _summary_tables(data):
        writer.writerow([title, *notes])
        writer.writerow(columns)
        writer.writerows(_visible_rows(rows))
    return out.getvalue().encode("utf-8-sig")


def _api(handler, server, user, path, body, reply):
    try:
        if path == CSV and "trend" in body:
            raise ValueError("CSV 仅支持汇总")
        data = read(server, body, web=path == STATS, authenticated_id=user["id"])
        if path == STATS:
            return reply(data)
        period = data["range"]
        raw = csv_bytes(data)
    except ValueError as exc:
        return reply({"error": str(exc)}, 400)
    except (OSError, sqlite3.Error):
        return reply({"error": "暂时无法读取"}, 503)
    handler.send_response(200)
    for k, v in author_stats_http.HEADERS.items():
        handler.send_header(k, v)
    handler.send_header("Content-Type", "text/csv; charset=utf-8")
    handler.send_header("Content-Disposition", f'attachment; filename="kline-{period}.csv"')
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(raw)


def serve(handler, server):
    return author_stats_http.serve(handler, server, game=GAME, assets=ASSETS,
                                   endpoints=(STATS, CSV), handle=_api)

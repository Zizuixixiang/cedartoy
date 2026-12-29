"""Read-only projections shared by the author page, CSV and MCP."""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
import io
import sqlite3
import time

from cedar_backend import author_stats_http
from . import GAME, PAGE as BASE, runtime

PAGE = BASE + "author-stats"
ASSETS = {PAGE: ("kline_tea/stats.html", "text/html"),
          PAGE + "/compat.js": ("kline_tea/compat.js", "text/javascript"),
          PAGE + "/app.js": ("kline_tea/stats.js", "text/javascript")}
ACCESS, STATS, CSV, FEEDBACK = (PAGE + "/" + x for x in ("access", "stats", "csv", "feedback"))
WINDOWS = {"1h": 3600, "24h": 86400, "7d": 604800, "14d": 1209600, "30d": 2592000, "all": None}
BJ = timezone(timedelta(hours=8))
MODES = {"human_solo": "自己玩", "agent_solo": "小机玩", "sync": "一起翻", "independent": "结算见"}
FEATURES = {"review": "复盘", "training": "成绩单", "notes": "个人笔记", "gallery": "图鉴"}
SMALL = "—"
GENERAL = "公共及其他操作"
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


def aggregate(db, period, now, mode="all", start=None, *, web=False):
    if start is None:
        start = report_start(period, now)
    begin = start - start % 60
    active = defaultdict(set)
    # A returning player may have started long before the selected window.
    first = dict(db.execute(
        "SELECT actor, min(minute) FROM usage WHERE active=1 AND minute<=? GROUP BY actor", (now,)))
    features = defaultdict(set)
    by_role = defaultdict(set)
    for stamp, actor, role, feature in db.execute("""
            SELECT min(minute),actor,role,feature FROM usage
            WHERE active=1 AND minute BETWEEN ? AND ?
            GROUP BY (minute+28800)/86400,actor,role,feature""", (begin, now)):
        day = datetime.fromtimestamp(stamp, BJ).date()
        active[day, role].add(actor)
        by_role[role].add(actor)
        if feature:
            features[feature].add(actor)
    users = by_role["human"] | by_role["ai"]
    newcomers = {actor for actor in users if first[actor] >= begin}
    today = datetime.fromtimestamp(now, BJ).date()
    complete_through = datetime.fromtimestamp(now+1, BJ).date()
    oldest = datetime.fromtimestamp(start, BJ).date()
    # Only enumerate observed dates for unbounded / very long ranges.
    if period == "all" or (today - oldest).days > 366:
        dates = sorted({day for day, _ in active}, reverse=True)
    else:
        dates = (today - timedelta(days=n) for n in range((today - oldest).days + 1))
    daily = []
    eligible = {1: set(), 7: set()}
    returned = {1: set(), 7: set()}
    for day in dates:
        row = [day.isoformat()]
        full_day = datetime.combine(day, datetime.min.time(), BJ).timestamp() >= start
        for role in ("human", "ai"):
            cohort = active.get((day, role), set())
            new = sum(x in newcomers and datetime.fromtimestamp(first[x], BJ).date() == day for x in cohort)
            row.extend([len(cohort), new])
            for offset in (1, 7):
                later = day + timedelta(days=offset)
                if not cohort or not full_day or later >= complete_through:
                    row.append(None)
                    continue
                # Union the eligible accounts and the matching pairs separately.
                # An account may return on several pairs, or only on a later pair.
                matches = cohort.intersection(active.get((later, role), ()))
                eligible[offset].update(cohort)
                returned[offset].update(matches)
                row.append(SMALL if len(cohort) == 1 else
                           f"{len(matches)} / {ratio(len(matches), len(cohort))}")
        daily.append(row)
    tables = [group("每日游玩", "日期 人类 首玩 次日 7日 小机 首玩 次日 7日", daily,
                    "按日去重，回访显示人数和比例。")]
    rounds = db.execute("""SELECT mode,turns,count(*),sum(done) FROM rounds
                           WHERE started BETWEEN ? AND ? GROUP BY mode,turns""", (start, now)).fetchall()
    total = sum(x[2] for x in rounds)
    done_total = sum(x[3] for x in rounds)
    summary = dict(active=len(users), first=len(newcomers), started=total, done=done_total,
                   completion=ratio(done_total, total),
                   note="首玩按历史首次。回访按账号去重，只计期内可完整观察次日或第 7 日的活跃账号。")
    for role in ("human", "ai"):
        summary[role] = dict(active=len(by_role[role]), first=len(by_role[role] & newcomers))
    for offset, key in ((1, "next_day"), (7, "day7")):
        n, d = len(returned[offset]), len(eligible[offset])
        summary[key] = dict(eligible=d, returned=n if d >= 2 else None,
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
    tables.append(group("主动使用", "功能 人数 使用率",
                        [[label, len(features[k]), ratio(len(features[k]), len(users))] for k, label in FEATURES.items()],
                        "使用率按活跃账号计算。"))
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
    if not isinstance(mode, str) or mode not in (*MODES, "all", "unlinked"):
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


def communication(db, begin, now, mode, *, web=False):
    # The denominator is the union of addressed rounds across commands, not
    # starts, caller count, or a sum of per-command round counts.
    results = []
    totals = dict(calls=0, web=0, tools=0)
    for linked in (True, False):
        if (linked and mode == "unlinked") or (not linked and mode not in ("all", "unlinked")):
            continue
        where = "minute BETWEEN ? AND ?"
        args = [begin, now]
        if mode in MODES:
            where += " AND mode=?"
            args.append(mode)
        else:
            # Only a recorded, known mode can contribute to per-round figures.
            placeholders = ",".join("?" for _ in MODES)
            where += f" AND mode {'IN' if linked else 'NOT IN'} ({placeholders})"
            args.extend(MODES)
        calls, addressed, players, rounds = db.execute(f"""
            SELECT coalesce(sum(calls),0),sum(CASE WHEN round_key<>'' THEN calls ELSE 0 END),
                   count(DISTINCT CASE WHEN round_key<>'' THEN actor END),count(DISTINCT nullif(round_key,''))
            FROM usage WHERE {where}""", args).fetchone()
        totals["calls"] += calls
        label = MODES.get(mode, "玩法明细") if linked else GENERAL
        if linked:
            average = None
            if rounds:
                average = round(addressed / rounds, 2) if players >= 2 and rounds >= 2 else SMALL
            totals.update(linked=calls, addressed=addressed or 0, rounds=rounds, per_round=average)
            note = ("每局次数只计有对局的调用，局数去重。" if rounds
                    else "浏览等调用可能不涉及具体对局。")
        else:
            totals["unlinked"] = calls
            note = "含查档案等及无玩法记录的旧调用，不计局均。"
        rows = []
        for cmd, count, size, people, assigned, actors in db.execute(f"""
                SELECT cmd,sum(calls),sum(bytes),count(DISTINCT actor),
                       sum(CASE WHEN round_key<>'' THEN calls ELSE 0 END),
                       count(DISTINCT CASE WHEN round_key<>'' THEN actor END)
                FROM usage WHERE {where} GROUP BY cmd ORDER BY 2 DESC,cmd""", args):
            # Source is recorded in the command name, independent of mode/round attribution.
            totals["web" if cmd.startswith("web.") else "tools"] += count
            per_round = None
            if linked and assigned:
                per_round = round(assigned / rounds, 2) if actors >= 2 and rounds >= 2 else SMALL
            rows.append([cmd, count, round(size/count, 1) if people >= 2 else SMALL,
                         size if people >= 2 else SMALL, per_round])
        results.append(group("游戏通信 · " + label, "指令 调用次数 每次返回字节 累计返回字节 每局调用次数",
                             rows, note))
        if web:
            # Expose the already redacted figures for layout, without parsing
            # prose or re-computing ratios from per-command rows in the client.
            summary = {"calls": calls}
            if linked:
                summary.update(rounds=rounds, per_round=average)
            results[-1]["summary"] = summary
    return totals, results


def read(server, params, *, web=False):
    period, mode, bounds = filters(params)
    with report_db(server) as db:
        now = int(time.time())
        if bounds:
            start, end = bounds
            # Do not manufacture active days beyond the current date.
            now = min(now, end-1)
        else:
            start = report_start(period, now)
        data = aggregate(db, period, now, mode, start, web=web)
        if bounds:
            data.update(start_date=params["start_date"], end_date=params["end_date"])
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


def csv_bytes(data):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["北京时间", data.get("start_date", data["range"]), data.get("end_date", ""),
                     "通信玩法", MODES.get(data["mode"], GENERAL if data["mode"] == "unlinked" else "全部玩法")])
    summary = data["summary"]
    writer.writerow(["时段汇总", summary["note"], data["missing"]])
    writer.writerow(["身份", "活跃", "首玩"])
    for label, counts in (("合计", summary), ("人类", summary["human"]), ("小机", summary["ai"])):
        writer.writerow([label, counts["active"], counts["first"]])
    writer.writerow(["开局", "完局", "完成率"])
    writer.writerow([summary["started"], summary["done"], summary["completion"] or SMALL])
    writer.writerow(["回访", "可观察账号", "回访账号", "回访率"])
    for label, key in (("次日", "next_day"), ("7日", "day7")):
        item = summary[key]
        writer.writerow([label, item["eligible"], item["returned"] if item["returned"] is not None else SMALL,
                         item["rate"] or SMALL])
    calls = data["communication"]
    writer.writerow(["总调用次数", "网页请求", "小机工具"])
    writer.writerow([calls["calls"], calls["web"], calls["tools"]])
    writer.writerow(["web. 前缀为网页请求，其余为小机工具。返回量按 UTF-8 文本计字节。"])
    fields = [("calls", "调用次数"), ("linked", "玩法调用次数"), ("unlinked", GENERAL),
              ("addressed", "涉及对局的调用"), ("rounds", "涉及局数"), ("per_round", "每局调用次数")]
    writer.writerow([label for key, label in fields if key in calls])
    writer.writerow([calls[key] if calls[key] is not None else SMALL for key, _ in fields if key in calls])
    for table in data["tables"]:
        writer.writerow([table["title"], table["note"]])
        writer.writerow(table["columns"])
        writer.writerows([SMALL if value is None else value for value in row] for row in table["rows"])
    return out.getvalue().encode("utf-8-sig")


def _api(handler, server, user, path, body, reply):
    try:
        data = read(server, body, web=path == STATS)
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

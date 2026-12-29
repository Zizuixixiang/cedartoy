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
SMALL = "样本不足"


def since(period, now):
    return now - WINDOWS[period] if WINDOWS[period] else 0


def ratio(n, d):
    return f"{100*n/d:.1f}%" if d else None


def group(label, columns, rows, note):
    return dict(title=label, columns=columns.split(), rows=rows, note=note)


def aggregate(db, period, now, mode="all", start=None, *, web=False):
    if start is None:
        start = since(period, now)
    begin = start - start % 60
    active = defaultdict(set)
    # A returning player may have started long before the selected window.
    first = dict(db.execute(
        "SELECT actor, min(minute) FROM usage WHERE active=1 AND minute<=? GROUP BY actor", (now,)))
    features = defaultdict(set)
    users = set()
    for stamp, actor, role, feature in db.execute("""
            SELECT min(minute),actor,role,feature FROM usage
            WHERE active=1 AND minute BETWEEN ? AND ?
            GROUP BY (minute+28800)/86400,actor,role,feature""", (begin, now)):
        day = datetime.fromtimestamp(stamp, BJ).date()
        active[day, role].add(actor)
        users.add(actor)
        if feature:
            features[feature].add(actor)
    today = datetime.fromtimestamp(now, BJ).date()
    complete_through = datetime.fromtimestamp(now+1, BJ).date()
    oldest = datetime.fromtimestamp(start if period != "all" else min(first.values(), default=now), BJ).date()
    daily = []
    # Large empty spans should not expand into centuries of zero rows.
    if (today - oldest).days > 366:
        oldest = min((day for day, _ in active), default=today)
    for n in range((today - oldest).days + 1):
        day = today - timedelta(days=n)
        row = [day.isoformat()]
        for role in ("human", "ai"):
            cohort = active[day, role]
            row.extend([len(cohort), sum(first[x] >= begin and datetime.fromtimestamp(first[x], BJ).date() == day for x in cohort)])
            for offset in (1, 7):
                later = day + timedelta(days=offset)
                complete = later < complete_through and datetime.combine(day, datetime.min.time(), BJ).timestamp() >= start
                returning = len(cohort & active[later, role])
                row.append((SMALL if len(cohort) == 1 else
                            f"{returning} / {ratio(returning,len(cohort))}") if complete and cohort else None)
        daily.append(row)
    tables = [group("每日游玩", "日期 人类 首玩 次日 7日 小机 首玩 次日 7日", daily,
                    "北京时间，按账号去重。首玩取本作首次有效使用。回访为当日与后续指定日的活跃交集人数及其占当日人数比例，仅比较完整日期。")]
    rounds = db.execute("""SELECT mode,turns,count(*),sum(done) FROM rounds
                           WHERE started BETWEEN ? AND ? GROUP BY mode,turns""", (start, now)).fetchall()
    total = sum(x[2] for x in rounds)
    lengths = sorted({15, 20, 30, 40} | {r[1] for r in rounds})
    for index, heading, labels in [(0, "玩法", MODES), (1, "局长", {x: f"{x} 日" for x in lengths})]:
        rows = []
        for key, name in labels.items():
            selected = [x for x in rounds if x[index] == key]
            count = sum(x[2] for x in selected)
            done = sum(x[3] for x in selected)
            rows.append([name, count, ratio(count, total), done, ratio(done, count)])
        tables.append(group("按" + heading, heading+" 开局 占比 完局 完成率", rows,
                            f"按所选时段开局的 {total} 局计算占比，每局只计一次。完成率为其中已完局数占该行开局数的比例。"))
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
                        "统计在所选时段内满 7 天未推进、目前仍停滞的局。双人取双方均已完成的天数。续玩后移出。少于两位开局者的进度不展示。"))
    tables.append(group("主动使用", "功能 人数 使用率",
                        [[label, len(features[k]), ratio(len(features[k]), len(users))] for k, label in FEATURES.items()],
                        f"分母为时段内的 {len(users)} 位活跃玩家，含人类和小机。排除自动刷新、查说明、查档案和单纯提交意见。"))
    tables.extend(communication(db, begin, now, mode, web=web))
    return dict(range=period, mode=mode, tables=tables)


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
            end = dates[1] + timedelta(days=1)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("请填写有效的起止日期，开始日期不能晚于结束日期") from None
        return period, mode, tuple(int(datetime.combine(d, datetime.min.time(), BJ).timestamp())
                                   for d in (dates[0], end))
    if not isinstance(period, str) or period not in WINDOWS or body.keys() - {"range", "mode"}:
        raise ValueError("统计时段无效")
    return period, mode, None


def communication(db, begin, now, mode, *, web=False):
    # The denominator is the union of addressed rounds across commands, not
    # starts, caller count, or a sum of per-command round counts.
    results = []
    for linked in (True, False):
        if (linked and mode == "unlinked") or (not linked and mode not in ("all", "unlinked")):
            continue
        where = "minute BETWEEN ? AND ? AND " + ("mode<>'unlinked'" if linked else "mode='unlinked'")
        args = [begin, now]
        if mode != "all":
            where += " AND mode=?"
            args.append(mode)
        calls, addressed, players, rounds = db.execute(f"""
            SELECT coalesce(sum(calls),0),sum(CASE WHEN round_key<>'' THEN calls ELSE 0 END),
                   count(DISTINCT CASE WHEN round_key<>'' THEN actor END),count(DISTINCT nullif(round_key,''))
            FROM usage WHERE {where}""", args).fetchone()
        label = MODES.get(mode, "全部玩法") if linked else "未关联"
        note = f"{label} · 有效调用 {calls} 次。"
        if linked:
            average = round(addressed / rounds, 2) if players >= 2 and rounds >= 2 else SMALL
            if rounds:
                note += f"其中 {addressed} 次涉及 {rounds} 局，局均 {average}。"
            note += "各指令局均仅用有归属的调用，除以筛选后涉及的全部去重对局，含跨日续局。"
        else:
            note += "通用指令、无法确认对局及迁移前的调用单列，不计入局均。"
        rows = []
        for cmd, count, size, people, assigned, actors in db.execute(f"""
                SELECT cmd,sum(calls),sum(bytes),count(DISTINCT actor),
                       sum(CASE WHEN round_key<>'' THEN calls ELSE 0 END),
                       count(DISTINCT CASE WHEN round_key<>'' THEN actor END)
                FROM usage WHERE {where} GROUP BY cmd ORDER BY 2 DESC,cmd""", args):
            per_round = None
            if linked and assigned:
                per_round = round(assigned / rounds, 2) if actors >= 2 and rounds >= 2 else SMALL
            rows.append([cmd, count, round(size/count, 1) if people >= 2 else SMALL,
                         size if people >= 2 else SMALL, per_round])
        results.append(group("游戏通信 · " + label, "指令 次数 平均字节 累计字节 局均次数", rows,
                             note + "仅计游戏返回的 UTF-8 文本，单人样本隐藏字节与均值。"))
        if web:
            # Expose the already redacted figures for layout, without parsing
            # prose or re-computing ratios from per-command rows in the client.
            summary = {"calls": calls}
            if linked:
                summary.update(rounds=rounds, per_round=average if rounds else None)
            results[-1]["summary"] = summary
    return results


def read(server, params, *, web=False):
    period, mode, bounds = filters(params)
    with report_db(server) as db:
        now = int(time.time())
        if bounds:
            start, end = bounds
            # Do not manufacture active days beyond the current date.
            now = min(now, end-1)
        else:
            start = since(period, now)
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
                     "通信玩法", MODES.get(data["mode"], "未关联" if data["mode"] == "unlinked" else "全部玩法")])
    for table in data["tables"]:
        writer.writerow([table["title"], table["note"]])
        writer.writerow(table["columns"])
        writer.writerows(table["rows"])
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

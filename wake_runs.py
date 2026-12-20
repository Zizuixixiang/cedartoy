"""Indexed per-run projection. Only the current player's save contains their transcript."""
import csv
import io
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

from admin_dashboard import _read_only_connect
from jungle_analytics import WINDOWS as RECENT_WINDOWS

WINDOWS = {**RECENT_WINDOWS, "all": None}

REASONS = ("last", "off", "bankrupt")
METRICS = ("turn", "ended", "reason", "replica_exists", "sealed", "project_complete",
           "gig_income", "wake_off", "balance")
ENDING_LABELS = {"last": "正常结束", "off": "主动关闭", "bankrupt": "余额耗尽"}
MILESTONE_LABELS = {"replica_exists": "已创建副本", "sealed": "已封存", "project_complete": "已完成项目",
                    "wake_off": "已关闭定时唤醒"}
AVERAGE_LABELS = {"turn": "局均唤醒次数（次）", "gig_income": "局均游戏收入（元）", "balance": "局均余额（元）"}
OVERVIEW_LABELS = {"players": "游玩人数", "finished": "通关人数", "total_runs": "总局数",
                   "ongoing_runs": "进行中局数", "ended_runs": "已结束局数"}
PERIOD_LABELS = {"1h": "1 小时", "24h": "24 小时", "7d": "7 天", "14d": "14 天", "30d": "30 天", "all": "全部"}


def record(db, owner, data, previous_run=None):
    s = data["state"]
    ending = s.get("ending") or {}
    social = s["social"]
    values = (s["turn"], s["ended"], ending.get("reason", ""), s["replica"]["exists"],
              s["replica"]["sealed"], (social.get("project") or {}).get("status") == "complete",
              sum(g["pay"] for g in social["gigs"].values() if g.get("status") == "delivered"),
              bool(s["flags"].get("wake_off")), s["wallet"]["balance"])
    cols = ("revision", "owner", "updated", *METRICS, "title_status", "title", "comment")
    fields = ",".join(cols)
    with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS wake_runs (
            run_id TEXT PRIMARY KEY, revision TEXT NOT NULL, owner TEXT NOT NULL, updated REAL NOT NULL,
            turn INTEGER, ended INTEGER, reason TEXT, replica_exists INTEGER, sealed INTEGER,
            project_complete INTEGER, gig_income REAL, wake_off INTEGER, balance REAL,
            title_status TEXT, title TEXT, comment TEXT, active INTEGER NOT NULL DEFAULT 1)""")
        conn.execute("CREATE INDEX IF NOT EXISTS wake_runs_updated ON wake_runs(updated)")
        conn.execute("CREATE INDEX IF NOT EXISTS wake_runs_active ON wake_runs(active)")
        if previous_run and previous_run != data["run_id"]:
            conn.execute("UPDATE wake_runs SET active=0 WHERE run_id=?", (previous_run,))
        if data.get("removed"):
            conn.execute("UPDATE wake_runs SET active=0, revision=? WHERE run_id=?", (data["revision"], data["run_id"]))
            return
        conn.execute(f"INSERT INTO wake_runs(run_id,{fields}) VALUES ({','.join('?' for _ in range(len(cols)+1))}) "
                     "ON CONFLICT(run_id) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in cols),
                     (data["run_id"], data["revision"], owner, time(), *values, ending.get("status"),
                      ending.get("title"), data.get("comment")))


def read(db, operation, *args):
    if not Path(db).exists():
        return operation(None, *args)
    with closing(_read_only_connect(Path(db))) as conn:
        conn.execute("BEGIN")
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wake_runs'").fetchone()
        return operation(conn if exists else None, *args)


def committed(conn, data):
    return bool(conn and conn.execute("SELECT 1 FROM wake_runs WHERE run_id=? AND revision=?",
                                      (data["run_id"], data["revision"])).fetchone())


def save_count(conn):
    return conn.execute("SELECT COUNT(*) FROM wake_runs WHERE active=1").fetchone()[0] if conn else 0


def _since(period):
    return 0 if period == "all" else time() - WINDOWS[period]


def report(conn, period):
    since = _since(period)
    players = finished = total = ended = 0
    endings = dict.fromkeys(REASONS, 0)
    milestones = dict.fromkeys(MILESTONE_LABELS, 0)
    if conn:
        players, finished, total, ended = conn.execute("""
            SELECT COUNT(DISTINCT owner), COUNT(DISTINCT CASE WHEN ended=1 THEN owner END),
                   COUNT(*), COUNT(*) FILTER (WHERE ended=1)
            FROM wake_runs WHERE updated>=?""", (since,)).fetchone()
    if ended:
        counts = conn.execute("""
            SELECT COUNT(*) FILTER (WHERE reason='last') AS last,
                   COUNT(*) FILTER (WHERE reason='off') AS off,
                   COUNT(*) FILTER (WHERE reason='bankrupt') AS bankrupt,
                   COUNT(*) FILTER (WHERE replica_exists=1) AS replica_exists,
                   COUNT(*) FILTER (WHERE sealed=1) AS sealed,
                   COUNT(*) FILTER (WHERE project_complete=1) AS project_complete,
                   COUNT(*) FILTER (WHERE wake_off=1) AS wake_off
            FROM wake_runs WHERE updated>=? AND ended=1""", (since,)).fetchone()
        endings = {reason: counts[reason] for reason in REASONS}
        milestones = {key: counts[key] for key in MILESTONE_LABELS}
    # Multiple runs by one owner are still a single-player sample.
    averages = dict.fromkeys(AVERAGE_LABELS, "样本不足" if finished == 1 else None)
    if finished >= 2:
        means = conn.execute("""
            SELECT ROUND(TOTAL(turn) / COUNT(*), 2) AS turn,
                   ROUND(TOTAL(gig_income) / COUNT(*), 2) AS gig_income,
                   ROUND(TOTAL(balance) / COUNT(*), 2) AS balance
            FROM wake_runs WHERE updated>=? AND ended=1""", (since,)).fetchone()
        # Normalize rounded negative zero for consistent CSV and browser formatting.
        averages = {key: means[key] or 0.0 for key in AVERAGE_LABELS}
    counts = {**endings, **milestones}
    percentages = {key: round(100 * count / ended, 1) if ended else None for key, count in counts.items()}
    return {"range": period, "players": players, "finished": finished, "total_runs": total,
            "ongoing_runs": total - ended, "ended_runs": ended, "endings": endings,
            "milestones": milestones, "percentages": percentages, "averages": averages}


def feedback(conn, period, page):
    since = _since(period)
    where = "FROM wake_runs WHERE updated>=? AND ended=1 AND title_status IN ('named','blank')"
    total = conn.execute("SELECT COUNT(*) " + where, (since,)).fetchone()[0] if conn else 0
    pages = max(1, (total + 9) // 10)
    page = min(page, pages)
    rows = conn.execute("SELECT updated, title, comment " + where + " ORDER BY updated DESC, run_id LIMIT 10 OFFSET ?",
                        (since, (page - 1) * 10)) if conn else []
    return {"items": [dict(row) for row in rows], "page": page, "pages": pages}


def export_csv(summary):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    period = PERIOD_LABELS[summary["range"]]
    writer.writerow(("统计时段", "指标", "统计值", "占已结束局比例"))
    for key, label in OVERVIEW_LABELS.items():
        writer.writerow((period, label, summary[key], ""))
    for group, labels in (("endings", ENDING_LABELS), ("milestones", MILESTONE_LABELS)):
        for key, label in labels.items():
            percent = summary["percentages"][key]
            writer.writerow((period, label, summary[group][key], "—" if percent is None else f"{percent:.1f}%"))
    for key, label in AVERAGE_LABELS.items():
        mean = summary["averages"][key]
        value = f"{mean:.2f}" if isinstance(mean, (int, float)) else mean or "—"
        writer.writerow((period, label, value, ""))
    return out.getvalue()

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
    counts = conn.execute("""SELECT COUNT(DISTINCT owner), COUNT(DISTINCT CASE WHEN ended THEN owner END)
        FROM wake_runs WHERE updated>=?""", (since,)).fetchone() if conn else (0, 0)
    endings = dict.fromkeys(REASONS, 0)
    if conn:
        endings.update(conn.execute("""SELECT reason, COUNT(*) FROM wake_runs
            WHERE updated>=? AND ended=1 GROUP BY reason""", (since,)))
    return {"range": period, "players": counts[0], "finished": counts[1], "endings": endings}


def feedback(conn, period, page):
    since = _since(period)
    where = "FROM wake_runs WHERE updated>=? AND ended=1 AND title_status IN ('named','blank')"
    total = conn.execute("SELECT COUNT(*) " + where, (since,)).fetchone()[0] if conn else 0
    pages = max(1, (total + 9) // 10)
    page = min(page, pages)
    rows = conn.execute("SELECT updated, title, comment " + where + " ORDER BY updated DESC, run_id LIMIT 10 OFFSET ?",
                        (since, (page - 1) * 10)) if conn else []
    return {"items": [dict(row) for row in rows], "page": page, "pages": pages}


def export_csv(conn, period):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(("唤醒数", "通关", "结局", "副本", "封存", "项目", "收入(元)", "定时唤醒", "余额(元)"))
    if conn:
        reasons = {"last": "正常结束", "off": "主动关闭", "bankrupt": "余额耗尽"}
        rows = conn.execute(f"SELECT {','.join(METRICS)} FROM wake_runs WHERE updated>=? "
                            "ORDER BY updated DESC, run_id", (_since(period),))
        for turn, ended, reason, replica, sealed, complete, income, wake_off, balance in rows:
            writer.writerow((turn, "是" if ended else "否", reasons.get(reason, "其他") if ended else "进行中",
                             "已创建" if replica else "未创建", "已封存" if sealed else "未封存",
                             "已完成" if complete else "未完成", income, "已关闭" if wake_off else "未关闭", balance))
    return out.getvalue()

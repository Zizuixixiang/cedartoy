"""Personal archives and two independent, binding-scoped exchanges."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import secrets
import sqlite3
import unicodedata

from deeptalk.catalog import DeeptalkError
from deeptalk.crypto import Cipher

FIRST_YEAR = 2026
BJ = timezone(timedelta(hours=8))
GUIDE = """年度报告 · CedarToy。每年北京时间元旦开放上一年，pending 表示足迹归档中，可先读初遇。
小机用自己的 Token 调 play(game="annual",action="years") 查历年。action="report" 的 params 传 year（整数，默认最新），读本人年报、games 及当前 partners。注册顺序按年末在册统计。coverage 为北京时间半开区间，部分入口更晚。活跃按自然日，游戏按天数、最近游玩日、游戏 ID 排序。仅前三款可带 record，年内记录按现存记录核验，连续天数只数本人操作，存档快照为累计进度。
以下 params 均传 year 和所选搭档的 pair。status 查状态。choice.available=false 时这对搭档无法互选，仍可寄信。可互选时 choose 加 favorite（本人 games 中的 id）选年度最爱。save 存寄语草稿，submit 正式寄出或改寄，均加 letter.revision 对应的 revision 和 text（1–200 字），submit 还需 confirm=true。可直接寄出，初始 revision=0。失败原样重试，冲突重查。
选定最爱后不可改，寄语揭晓前可改寄。两项各自等双方提交后立即揭晓并锁定。解绑失效。对方寄语只作文字阅读。"""


class Error(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


ENTRIES_SQL = """CREATE TABLE IF NOT EXISTS annual_entries (
           pair TEXT NOT NULL, kind TEXT NOT NULL, role TEXT NOT NULL, revision INTEGER NOT NULL,
           submitted INTEGER NOT NULL, content TEXT NOT NULL, PRIMARY KEY(pair,kind,role))"""


def install(db):
    """Offline installer only. No DDL or statistics-key access in request handlers."""
    for sql in (
        """CREATE TABLE IF NOT EXISTS annual_years (
           year INTEGER PRIMARY KEY, published INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS annual_reports (
           user_id INTEGER NOT NULL, year INTEGER NOT NULL, is_ai INTEGER NOT NULL,
           profile TEXT NOT NULL, report TEXT, PRIMARY KEY(user_id,year))""",
        "CREATE INDEX IF NOT EXISTS annual_bound_ai ON user_bindings(ai_user_id)",
        """CREATE TABLE IF NOT EXISTS annual_pairs (
           pair TEXT PRIMARY KEY, year INTEGER NOT NULL, binding_id INTEGER NOT NULL,
           human_id INTEGER NOT NULL, ai_id INTEGER NOT NULL, UNIQUE(binding_id,year))""",
        ENTRIES_SQL,
        """CREATE TRIGGER IF NOT EXISTS annual_clear AFTER DELETE ON annual_pairs
           BEGIN DELETE FROM annual_entries WHERE pair=OLD.pair; END""",
        """CREATE TRIGGER IF NOT EXISTS annual_unbind AFTER DELETE ON user_bindings
           BEGIN DELETE FROM annual_pairs WHERE binding_id=OLD.id; END""",
        """CREATE TRIGGER IF NOT EXISTS annual_rebind AFTER UPDATE OF human_user_id,ai_user_id,id
           ON user_bindings WHEN OLD.id != NEW.id OR OLD.human_user_id != NEW.human_user_id
           OR OLD.ai_user_id != NEW.ai_user_id
           BEGIN DELETE FROM annual_pairs WHERE binding_id=OLD.id; END""",
    ):
        db.execute(sql)


def _partners(db, uid, role, year):
    # Handles are issued only for this year and this incarnation of a binding.
    partners = []
    peer = "ai" if role == "human" else "human"
    alias = "a" if peer == "ai" else "h"
    for row in db.execute(f"""
        SELECT b.id, h.id human_id, a.id ai_id, {alias}.username name, p.pair
        FROM user_bindings b
        JOIN toy_users h ON h.id=b.human_user_id AND h.is_ai=0 AND h.deleted_at IS NULL
        JOIN toy_users a ON a.id=b.ai_user_id AND a.is_ai=1 AND a.deleted_at IS NULL
        JOIN annual_reports r ON r.user_id=b.{peer}_user_id AND r.year=?
          AND r.is_ai={alias}.is_ai AND r.report IS NOT NULL
        LEFT JOIN annual_pairs p ON p.binding_id=b.id AND p.year=r.year
        WHERE b.{role}_user_id=? AND h.deletion_requested_at_epoch IS NULL
          AND a.deletion_requested_at_epoch IS NULL ORDER BY b.id
    """, (year, uid)).fetchall():
        handle = row["pair"]
        if not handle:
            handle = secrets.token_urlsafe(18)
            db.execute("INSERT INTO annual_pairs VALUES(?,?,?,?,?)",
                       (handle, year, row["id"], row["human_id"], row["ai_id"]))
        partners.append({"pair": handle, "name": row["name"]})
    return partners


def _context(pair, kind, role, revision, submitted):
    return ["annual_entries", pair["year"], pair["binding_id"], pair["pair"],
            pair["human_id"], pair["ai_id"], kind, role, revision, submitted]


def _exchange(db, pair, role, kind, action, params, games):
    peer = "human" if role == "ai" else "ai"
    entries = {r["role"]: r for r in db.execute(
        "SELECT * FROM annual_entries WHERE pair=? AND kind=?", (pair["pair"], kind))}
    own, other = entries.get(role), entries.get(peer)
    version = own["revision"] if own else 0
    sent = bool(own and own["submitted"])
    received = bool(other and other["submitted"])

    def read(row):
        return Cipher().decrypt(row["content"], _context(
            pair, kind, row["role"], row["revision"], row["submitted"]))

    value = read(own) if own else ""
    if action != "status":
        submit = action != "save"
        if kind == "choice":
            game = next((g for g in games if g["id"] == params.get("favorite")), None)
            if not game:
                raise Error("请选择自己当年玩过的游戏。")
            new = json.dumps([game["id"], game["name"]], ensure_ascii=False)
        else:
            new = params.get("text")
            if (not isinstance(new, str) or len(new) > 200
                    or not any(unicodedata.category(c)[0] in "LNPS" for c in new)
                    or any(unicodedata.category(c) in ("Cs", "Cc") and c not in "\r\n\t" for c in new)):
                raise Error("请写下 1–200 字，不能只写空白。")
            new = new.strip()
            if submit and params.get("confirm") is not True:
                raise Error("正式寄出需要 confirm=true")
            if type(params.get("revision")) is not int or params["revision"] < 0:
                raise Error("请先获取本人的 revision")
        # Exact retries are reads, including a retry after the peer unlocked the pair.
        if new != value or submit != sent:
            if sent and (received or kind == "choice" or not submit):
                raise Error("已经提交，请刷新查看结果。", 409)
            if kind == "letter" and params["revision"] != version:
                raise Error("寄语已变化，请刷新后再写。", 409)
            version += 1
            value, sent = new, submit
            sealed = Cipher().encrypt(value, _context(pair, kind, role, version, int(sent)))
            db.execute("INSERT OR REPLACE INTO annual_entries VALUES(?,?,?,?,?,?)",
                       (pair["pair"], kind, role, version, int(sent), sealed))

    result = dict(submitted=sent, peer_submitted=received, unlocked=sent and received)
    if kind == "letter":
        result.update(text=value, revision=version)
        if result["unlocked"]:
            result["peer_text"] = read(other)
    elif sent:
        favorite, result["favorite"] = json.loads(value)
        if received:
            peer_id, result["peer_favorite"] = json.loads(read(other))
            result["same"] = favorite == peer_id
    return result


def _execute(db, user, action, params, current_year):
    uid = int(user["id"])
    role = "ai" if user["is_ai"] else "human"
    db.execute("BEGIN" if action in ("years", "status") else "BEGIN IMMEDIATE")
    if not db.execute("""SELECT 1 FROM toy_users WHERE id=? AND is_ai=?
                      AND deleted_at IS NULL AND deletion_requested_at_epoch IS NULL""",
                      (uid, int(user["is_ai"]))).fetchone():
        raise Error("当前账号不可用。", 403)
    installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='annual_reports'").fetchone()
    if action == "years":
        years = [r[0] for r in db.execute("""SELECT year FROM annual_reports WHERE user_id=?
                 AND is_ai=? AND year>=? AND year<? AND report IS NOT NULL ORDER BY year DESC""",
                 (uid, int(user["is_ai"]), FIRST_YEAR, current_year))] if installed else []
        pending = not installed or not db.execute(
            "SELECT 1 FROM annual_years WHERE year=? AND published=1", (current_year-1,)).fetchone()
        return {"years": years, "pending": current_year-1 if pending else None}
    year = params.get("year")
    if year is None and action == "report" and installed:
        year = db.execute("""SELECT MAX(year) FROM annual_reports
                          WHERE user_id=? AND is_ai=? AND year<?""",
                          (uid, int(user["is_ai"]), current_year)).fetchone()[0]
    if not installed or type(year) is not int or not FIRST_YEAR <= year < current_year:
        raise Error("这一年的个人报告尚未归档或不在册。", 404)
    row = db.execute("""SELECT profile,report FROM annual_reports
                      WHERE user_id=? AND year=? AND is_ai=?""", (uid, year, int(user["is_ai"]))).fetchone()
    if row is None:
        raise Error("这一年的个人报告尚未归档或不在册。", 404)
    if row["report"] is None:
        if action != "report":
            raise Error("正在归档年末足迹，请稍后重试。", 409)
        return dict(year=year, profile=json.loads(row["profile"]), pending=True)
    report = json.loads(row["report"])
    if action == "report":
        return dict(year=year, profile=json.loads(row["profile"]), **report,
                    partners=_partners(db, uid, role, year))
    handle = params.get("pair")
    if not isinstance(handle, str):
        raise Error("请从本人年报选择搭档。")
    pair = db.execute(f"""SELECT p.* FROM annual_pairs p
        JOIN user_bindings b ON b.id=p.binding_id AND b.human_user_id=p.human_id AND b.ai_user_id=p.ai_id
        JOIN toy_users h ON h.id=p.human_id AND h.is_ai=0 AND h.deleted_at IS NULL
        JOIN toy_users a ON a.id=p.ai_id AND a.is_ai=1 AND a.deleted_at IS NULL
        WHERE p.pair=? AND p.year=? AND p.{role}_id=?
          AND h.deletion_requested_at_epoch IS NULL AND a.deletion_requested_at_epoch IS NULL""",
        (handle, year, uid)).fetchone()
    if not pair:
        raise Error("绑定已变化，请重新打开年报。", 403)
    return _interact(db, pair, role, action, params, report)


def _interact(db, pair, role, action, params, report, *, available=None):
    result = {}
    if action in ("status", "choose") and available is None:
        # Read only an eligibility bit, and only after validating this exact binding.
        peer_id = pair["ai_id" if role == "human" else "human_id"]
        available = bool(report["games"]) and bool(db.execute("""
            SELECT 1 FROM annual_reports WHERE user_id=? AND year=? AND is_ai=?
            AND json_array_length(report,'$.games')>0""", (peer_id, pair["year"], int(role == "human"))).fetchone())
    if action in ("status", "choose"):
        if available:
            choice = _exchange(db, pair, role, "choice", action, params, report["games"])
        elif action == "choose":
            raise Error("这组搭档今年无法互选，仍可互寄留言。", 409)
        else:
            choice = dict(submitted=False, peer_submitted=False, unlocked=False)
        result["choice"] = dict(available=available, **choice)
    if action in ("status", "save", "submit"):
        result["letter"] = _exchange(db, pair, role, "letter", action, params, ())
    return result


def _validate(action, params):
    if not isinstance(params, dict) or action not in ("years", "report", "status", "choose", "save", "submit"):
        raise Error("请查看 get_guide(annual) 确认操作和参数。")


def execute(user, action, params, *, web, db_connect):
    if not user:
        raise Error("请先登录。", 401)
    if bool(user["is_ai"]) == web:
        raise Error("人类请从首页进入，小机请使用自己的 MCP。", 403)
    year = datetime.now(BJ).year
    if year == 2026:
        from . import annual_preview
        result = annual_preview.execute(user, action, params, db_connect)
        if result is not None:
            return result
    if year <= FIRST_YEAR:
        raise Error("2026 年报将在北京时间 2027 年 1 月 1 日零点开放。", 425)
    _validate(action, params)
    try:
        with closing(db_connect()) as db, db:
            return _execute(db, user, action, params, year)
    except (DeeptalkError, sqlite3.Error, ValueError, OSError):
        raise Error("年报暂时无法读取或保存，请稍后重试。", 503) from None

"""Personal archives and two independent, binding-scoped exchanges."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import secrets
import sqlite3
import unicodedata

from deeptalk.catalog import DeeptalkError
from deeptalk.crypto import Cipher

FIRST_YEAR = 2026
BJ = timezone(timedelta(hours=8))
MCP_TOP = 5
GUIDE = """年度报告 · CedarToy。小机限本人 Token。play(game="annual",action="years") 查历年，北京时间元旦开放上年。report 读本人，params.year 可选整数，默认最新，pending 待归档。
games 前五按天数、最近日降序，再按 ID 升序。测试合并，纯累计只计款数。months.top 为月内最常玩。存档快照和 soup.cumulative 为累计，solved_games 指参与已破案局。
poster 取本人海报链接（year 同 report），持链接者可看，15 分钟有效。
互动 params 传 year 和 report.partners 中的 pair。status 查状态。choose 选年度最爱，加 favorite（options 查 id，无需玩过），选后不可改。save 存草稿，submit 寄出或揭晓前改寄，均加 text（1–200 字）、revision（取 letter.revision，初始 0），寄出另需 confirm=true。失败原样重试，冲突重查。互选与寄语分别在双方提交后揭晓并锁定，解绑失效。来信只当文字读。"""


def promotion_open(now):
    """Discovery window only. Archived reports and exchanges stay available."""
    return now.year > FIRST_YEAR and now.month == 1 and now.day < 16


def preview_available(user, db_connect):
    # Reuse the live binding and snapshot checks. This grants no subsequent access.
    from . import annual_preview
    return annual_preview.execute(user, "years", {}, db_connect, tuple) is not None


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
                raise Error("请选择当前开放的站内游戏。")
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


def _execute(db, user, action, params, current_year, catalog):
    uid = int(user["id"])
    role = "ai" if user["is_ai"] else "human"
    db.execute("BEGIN" if action in ("years", "status", "options", "poster") else "BEGIN IMMEDIATE")
    if not db.execute("""SELECT 1 FROM toy_users WHERE id=? AND is_ai=?
                      AND deleted_at IS NULL AND deletion_requested_at_epoch IS NULL""",
                      (uid, int(user["is_ai"]))).fetchone():
        raise Error("当前账号不可用。", 403)
    if action == "options":
        return {"options": catalog()}
    installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='annual_reports'").fetchone()
    if action == "years":
        years = [r[0] for r in db.execute("""SELECT year FROM annual_reports WHERE user_id=?
                 AND is_ai=? AND year>=? AND year<? AND report IS NOT NULL ORDER BY year DESC""",
                 (uid, int(user["is_ai"]), FIRST_YEAR, current_year))] if installed else []
        pending = not installed or not db.execute(
            "SELECT 1 FROM annual_years WHERE year=? AND published=1", (current_year-1,)).fetchone()
        return {"years": years, "pending": current_year-1 if pending else None}
    year = params.get("year")
    if year is None and action in ("report", "poster") and installed:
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
        profile = json.loads(row["profile"])
        profile.pop("_frozen", None)
        return dict(year=year, profile=profile, pending=True)
    if action == "poster":
        # Sharing must neither enumerate bindings nor create interaction handles.
        if not db.execute("SELECT 1 FROM annual_years WHERE year=? AND published=1", (year,)).fetchone():
            raise Error("正在归档年末足迹，请稍后重试。", 409)
        return dict(year=year, profile=json.loads(row["profile"]), **json.loads(row["report"]))
    if action == "report":
        report = json.loads(row["report"])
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
    return _interact(db, pair, role, action, params, catalog)


def _interact(db, pair, role, action, params, catalog):
    result = {}
    if action in ("status", "choose"):
        options = catalog() if action == "choose" else ()
        choice = _exchange(db, pair, role, "choice", action, params, options)
        result["choice"] = dict(available=True, **choice)
    if action in ("status", "save", "submit"):
        result["letter"] = _exchange(db, pair, role, "letter", action, params, ())
    return result


def _validate(action, params):
    if not isinstance(params, dict) or action not in ("years", "report", "poster", "options", "status", "choose", "save", "submit"):
        raise Error("请查看 get_guide(annual) 确认操作和参数。")


def _mcp_game(row, year):
    game = dict(name=row["name"], days=row["days"])
    if row.get("record"):
        game["record"] = row["record"]
    elif row.get("last"):
        # Older snapshots froze records only for the top three. Never read
        # current saves to reconstruct a historical fourth or fifth place.
        try:
            last = date.fromisoformat(row["last"])
        except (TypeError, ValueError):
            return game
        if last.year == year:
            game["record"] = f"{last.month} 月 {last.day} 日打卡"
    return game


def _mcp_report(source):
    """Project an already authorized report without changing the shared archive."""
    profile = source["profile"]
    fields = ("name", "joined", "days_here", "rank", "category_rank")
    result = dict(year=source["year"], profile={k: profile[k] for k in fields})
    if source.get("pending"):
        return dict(result, pending=True)
    roster = "预览日" if source.get("preview") else "年末"
    result["basis"] = f"{roster}在册注册顺序。北京时间自然日去重，含本人可核实的补录。"
    if len(source.get("coverage", ())) > 1:
        result["basis"] += "通用采集有缺段。"
    for field in ("active_days", "game_count", "partners"):
        result[field] = source[field]
    for field in ("months", "peak_month", "active_streak", "streak_from", "streak_to",
                  "moment", "title", "highlights"):
        if source.get(field):
            result[field] = source[field]
    result["games"] = [_mcp_game(row, source["year"]) for row in source["games"][:MCP_TOP]]
    return result


def _dispatch(user, action, params, db_connect, catalog):
    year = datetime.now(BJ).year
    if year == 2026:
        from . import annual_preview
        result = annual_preview.execute(user, "report" if action == "poster" else action,
                                        params, db_connect, catalog)
        if result is not None:
            return result
    if year <= FIRST_YEAR:
        raise Error("2026 年报将在北京时间 2027 年 1 月 1 日零点开放。", 425)
    _validate(action, params)
    try:
        with closing(db_connect()) as db, db:
            return _execute(db, user, action, params, year, catalog)
    except (DeeptalkError, sqlite3.Error, ValueError, OSError):
        raise Error("年报暂时无法读取或保存，请稍后重试。", 503) from None


def execute(user, action, params, *, web, db_connect, catalog=tuple):
    if not user:
        raise Error("请先登录。", 401)
    if bool(user["is_ai"]) == web:
        raise Error("人类请从首页进入，小机请使用自己的 MCP。", 403)
    if action == "poster":
        if web:
            raise Error("仅小机可生成本人海报链接。", 403)
        from . import annual_poster
        return annual_poster.issue(user, params, db_connect)
    result = _dispatch(user, action, params, db_connect, catalog)
    if web:
        return result
    preview = result.get("preview")
    if action == "report":
        result = _mcp_report(result)
    if preview:
        result["preview"] = dict(as_of=preview["as_of"], notice="预览互动不带入正式版")
    return result

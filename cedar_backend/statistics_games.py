"""Transactional, aggregate-only source accounting for the three Cedar games.

An explicit installer prepares each source. The collector uses only read-only
snapshots and copies changed buckets to the independent statistics database.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
BEIJING = timezone(timedelta(hours=8))
SOURCES = {
    "eco": ("SESSIONS_DB", ROOT / "data/sessions.db"),
    "turtle_soup": ("TURTLE_SOUP_DB", ROOT / "turtle-soup/backend/turtle_soup.db"),
    "duel": ("DUEL_DB_PATH", ROOT / "vendor/duel/data/duel.db"),
}
NOW = "(CAST(strftime('%s','now') AS INTEGER) / 60 * 60)"
REV = "(SELECT COALESCE(MAX(rev),0)+1 FROM stat_game_bins)"


TRIGGERS = {
    "eco": ("eco_delete", "eco_transfer"),
    "turtle_soup": ("soup_open", "soup_close"),
    "duel": ("duel_terminal_add", "duel_terminal_change", "duel_finish_insert", "duel_finish_update",
             "duel_gauge_add", "duel_gauge_remove", "duel_gauge_move"),
}


def _enabled(db):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='stat_game_spans'").fetchone()
    return exists and db.execute("SELECT 1 FROM stat_game_spans WHERE ended IS NULL").fetchone()


def _bin(ts, key, amount="1", mode="sum"):
    """Arguments are internal SQL expressions, never request parameters."""
    update = {"sum": "n+excluded.n", "max": "MAX(n,excluded.n)", "last": "excluded.n"}[mode]
    return f"""INSERT INTO stat_game_bins(ts,metric,n,rev)
        VALUES({ts},{key},{amount},{REV}) ON CONFLICT(ts,metric) DO UPDATE SET
        n={update},rev=excluded.rev"""


def _trigger(db, name, event, body, when=""):
    db.execute(f"DROP TRIGGER IF EXISTS stat_game_{name}")
    db.execute(f"CREATE TRIGGER stat_game_{name} AFTER {event} {when} BEGIN {body}; END")


def _soup(db, first):
    # Capture the true winner at the first state transition, before cleanup can
    # unlink player references. A later close retry cannot count a second time.
    if first:
        for key,field,predicate in (("opened","created_at","1"),("closed","finished_at","status='finished'"),
                                    ("solved","finished_at","status='finished' AND winner_id IS NOT NULL")):
            # Soup stores Beijing local wall times, unlike Duel's offset ISO times.
            for ts,n in db.execute(f"""SELECT CAST(strftime('%s',{field},'-8 hours') AS INTEGER)/60*60,COUNT(*)
                FROM rooms WHERE {predicate} AND {field} IS NOT NULL GROUP BY 1"""):
                if ts is not None:
                    db.execute(_bin("?", "?", "?"),(ts,key,n))
    _trigger(db, "soup_open", "INSERT ON rooms", _bin(NOW, "'opened'"))
    end = _bin(NOW, "'closed'") + ";" + _bin(NOW, "'solved'", "NEW.winner_id IS NOT NULL")
    _trigger(db, "soup_close", "UPDATE OF status ON rooms", end,
             "WHEN NEW.status='finished' AND OLD.status <> 'finished'")


def _eco(db, first):
    # Current life only. Counters and cohort facts survive replacing/deleting it.
    db.execute("""CREATE TABLE IF NOT EXISTS stat_eco_life(
        player_id TEXT PRIMARY KEY, born INTEGER NOT NULL, continued INTEGER NOT NULL DEFAULT 0,
        assisted INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID""")
    _trigger(db, "eco_delete", "DELETE ON eco_sessions",
             "DELETE FROM stat_eco_life WHERE player_id=OLD.player_id")
    _trigger(db, "eco_transfer", "UPDATE OF player_id ON eco_sessions",
             "UPDATE stat_eco_life SET player_id=NEW.player_id WHERE player_id=OLD.player_id",
             "WHEN NEW.player_id <> OLD.player_id")


def eco_change(db, player_id, now, *, new=False, imported=False, days=0, assist=False, active=False):
    """Called inside the committed eco save mutation. Installed only by migration."""
    if not _enabled(db):
        return
    minute = int(now) // 60 * 60
    if imported:
        db.execute("DELETE FROM stat_eco_life WHERE player_id=?", (player_id,))
        return
    if new:
        db.execute("INSERT OR REPLACE INTO stat_eco_life (player_id,born) VALUES (?,?)", (player_id, minute))
        db.execute(_bin("?", "'opened'"), (minute,))
    if days > 0:
        db.execute(_bin("?", "'days'", "?"), (minute, days))
    if not (active or assist):
        return
    life = db.execute("SELECT born,continued,assisted FROM stat_eco_life WHERE player_id=?",
                      (player_id,)).fetchone()
    if life is None:
        return  # no invented birth for an imported or pre-rollout save
    born, continued, assisted = life
    if not continued and (born+28800)//86400 < (minute+28800)//86400:
        db.execute("UPDATE stat_eco_life SET continued=1 WHERE player_id=?", (player_id,))
        db.execute(_bin("?", "'continued'"), (born,))
    if assist and not assisted:
        db.execute("UPDATE stat_eco_life SET assisted=1 WHERE player_id=?", (player_id,))
        db.execute(_bin("?", "'assisted'"), (born,))


def _duel(db, first):
    from scripts.init_duel_lifetime import DEMO_IDS
    db.execute("""CREATE TABLE IF NOT EXISTS stat_duel_terminal(
        room_id TEXT PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, outcome TEXT NOT NULL
        ) WITHOUT ROWID""")
    # Materialize the cross table using only the identity of a room and its
    # classification. Removing the original room must never decrement it.
    new_bin = _bin("NEW.ts", "'end.'||NEW.kind||'.'||NEW.outcome")
    old_bin = _bin("OLD.ts", "'end.'||OLD.kind||'.'||OLD.outcome", "-1")
    _trigger(db, "duel_terminal_add", "INSERT ON stat_duel_terminal", new_bin)
    _trigger(db, "duel_terminal_change", "UPDATE ON stat_duel_terminal", old_bin+";"+new_bin,
             "WHEN NEW.ts<>OLD.ts OR NEW.kind<>OLD.kind OR NEW.outcome<>OLD.outcome")

    def outcome(status, reason, archive):
        return f"""CASE WHEN {status}='archived' THEN {archive}
          WHEN {reason}='game_result' THEN 'normal'
          WHEN {reason}='resignation' THEN 'resign'
          WHEN {reason}='participant_left' THEN 'forfeit' ELSE 'other' END"""
    def kind(id_expr):
        return f"CASE WHEN EXISTS (SELECT 1 FROM room_invites i WHERE i.room_id={id_expr}) THEN 'invite' ELSE 'ordinary' END"

    def minute(ts):
        return f"COALESCE(CAST(strftime('%s',{ts}) AS INTEGER)/60*60,-1)"

    # Queries below also validate that the existing lifetime installer has run.
    if first:
        db.execute(f"""INSERT INTO stat_duel_terminal SELECT r.room_id, {minute('r.terminal_at')},
                    {kind('r.room_id')}, {outcome('r.status', 'r.terminal_reason', "'archive_unknown'")}
                    FROM rooms r WHERE r.status IN ('archived','finished') AND r.room_id NOT IN ({DEMO_IDS})
                    AND NOT EXISTS (SELECT 1 FROM stat_duel_terminal t WHERE t.room_id=r.room_id)""")
        # Invitation rooms have been excluded by record_terminal_room since
        # their introduction. Explicit terminal notifications carry the same
        # timestamp as the transition; an individual participant leaving may not.
        db.execute(f"""WITH dates AS (
                    SELECT reference_id,
                      MIN(CASE WHEN summary LIKE '%房间已结束' THEN created_at END) AS archived_at,
                      MIN(CASE WHEN summary LIKE '%对局已结束' THEN created_at END) AS finished_at
                    FROM notifications WHERE category='game' AND event_type='finished'
                      AND (summary LIKE '%房间已结束' OR summary LIKE '%对局已结束') GROUP BY reference_id)
                    INSERT INTO stat_duel_terminal SELECT l.room_id,
                    {minute("COALESCE(a.terminal_at,CASE l.state WHEN 'archived' THEN d.archived_at ELSE d.finished_at END)")},
                    CASE WHEN a.room_id IS NOT NULL THEN 'ordinary' ELSE 'unknown' END,
                    {outcome('l.state', 'a.terminal_reason', "'archive_unknown'")}
                    FROM admin_duel_records l LEFT JOIN achievement_matches a USING(room_id)
                    LEFT JOIN dates d ON l.room_id=d.reference_id
                    WHERE l.state IN ('finished','archived') AND NOT EXISTS
                    (SELECT 1 FROM rooms r WHERE r.room_id=l.room_id)
                    AND NOT EXISTS (SELECT 1 FROM stat_duel_terminal t WHERE t.room_id=l.room_id)
                    AND l.room_id NOT IN ({DEMO_IDS})""")


    for name,event,archive,when in [
        ("insert","INSERT", "'archive_unknown'", ""),
        ("update","UPDATE OF status", """CASE WHEN OLD.status='playing' AND OLD.revision>0 THEN 'archive_started'
            WHEN OLD.status IN ('pending','waiting','playing') THEN 'archive_unstarted' ELSE 'archive_unknown' END""",
         "AND OLD.status<>NEW.status"),
    ]:
        db_outcome = outcome("NEW.status","NEW.terminal_reason",archive)
        _trigger(db, "duel_finish_"+name, event+" ON rooms",
                 f"""INSERT INTO stat_duel_terminal VALUES(NEW.room_id,{minute('NEW.terminal_at')},
                   {kind('NEW.room_id')},{db_outcome}) ON CONFLICT(room_id) DO UPDATE SET
                   ts=excluded.ts,kind=excluded.kind,outcome=excluded.outcome""",
                 f"WHEN NEW.status IN ('finished','archived') AND NEW.room_id NOT IN ({DEMO_IDS}) {when}")

    playing = lambda p: f"({p}status='playing' AND {p}revision>0)"
    idle = lambda p: f"({p}status IN ('pending','waiting') OR ({p}status='playing' AND {p}revision=0))"
    db.execute("""CREATE TABLE IF NOT EXISTS stat_duel_gauge(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),playing INTEGER NOT NULL,idle INTEGER NOT NULL)""")
    db.execute(f"""INSERT OR REPLACE INTO stat_duel_gauge SELECT 1, COALESCE(SUM({playing('')}),0),
                  COALESCE(SUM({idle('')}),0) FROM rooms WHERE room_id NOT IN ({DEMO_IDS})""")
    gauge = lambda field: f"(SELECT {field} FROM stat_duel_gauge WHERE singleton=1)"
    samples = ";".join((_bin(NOW, "'peak'", gauge("playing"), "max"),
                        _bin(NOW, "'playing'", gauge("playing"), "last"),
                        _bin(NOW, "'idle'", gauge("idle"), "last")))
    for stmt in samples.split(";"):
        db.execute(stmt)
    for name,event,p,i,who in [
        ("add","INSERT",playing("NEW."),idle("NEW."),"NEW"),
        ("remove","DELETE","-"+playing("OLD."),"-"+idle("OLD."),"OLD"),
        ("move","UPDATE OF status,revision",playing("NEW.")+"-"+playing("OLD."),
         idle("NEW.")+"-"+idle("OLD."),"NEW"),
    ]:
        _trigger(db,"duel_gauge_"+name,event+" ON rooms",
                 f"UPDATE stat_duel_gauge SET playing=playing+({p}),idle=idle+({i}) WHERE singleton=1;"+samples,
                 f"WHEN (({p})<>0 OR ({i})<>0) AND {who}.room_id NOT IN ({DEMO_IDS})")


def disable(db, game):
    """Disable source-local hooks atomically and retain the checkpoint and all counts."""
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM stat_game_source WHERE name=? AND version=1", (game,)).fetchone():
        raise ValueError("统计来源或版本不符")
    for name in TRIGGERS[game]:
        db.execute("DROP TRIGGER IF EXISTS stat_game_" + name)
    db.execute("UPDATE stat_game_spans SET ended=? WHERE ended IS NULL", (int(time.time()),))


def install(db, game):
    """One writer transaction, never called by the dashboard or collector."""
    db.execute("BEGIN IMMEDIATE")
    probes = {"eco":"SELECT player_id,save_data FROM eco_sessions LIMIT 0",
              "turtle_soup":"SELECT id,status,winner_id,finished_at FROM rooms LIMIT 0",
              "duel":"SELECT room_id,state FROM admin_duel_records LIMIT 0"}
    db.execute(probes[game])
    db.execute("""CREATE TABLE IF NOT EXISTS stat_game_source(
        name TEXT PRIMARY KEY, version INTEGER NOT NULL, started INTEGER NOT NULL,
        generation TEXT NOT NULL) WITHOUT ROWID""")
    meta = db.execute("SELECT name,version FROM stat_game_source").fetchall()
    if meta and tuple(meta[0]) != (game, 1):
        raise ValueError("统计来源或版本不符")
    db.execute("""CREATE TABLE IF NOT EXISTS stat_game_bins(
        ts INTEGER NOT NULL, metric TEXT NOT NULL, n INTEGER NOT NULL, rev INTEGER NOT NULL UNIQUE,
        PRIMARY KEY(ts,metric)) WITHOUT ROWID""")
    db.execute("CREATE TABLE IF NOT EXISTS stat_game_spans(id INTEGER PRIMARY KEY, started INTEGER NOT NULL, ended INTEGER)")
    open_span = _enabled(db)
    if not open_span:
        db.execute("INSERT INTO stat_game_spans(started) VALUES (?)", (int(time.time()),))
    if game == "eco" and meta and not open_span:
        # An import/restart while the writer was disabled cannot be correlated.
        db.execute("DELETE FROM stat_eco_life")
    {"eco":_eco,"duel":_duel,"turtle_soup":_soup}[game](db, not meta or (not open_span and game=="duel"))
    db.execute("INSERT OR IGNORE INTO stat_game_source VALUES (?,1,?,?)",
               (game, int(time.time()), uuid.uuid4().hex))


def _day(ts):
    return (ts+28800)//86400*86400-28800


def _month(ts):
    return int(datetime.fromtimestamp(ts,BEIJING).replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())


def _next_month(ts):
    return _month(_month(ts)+32*86400)


def _roll_changed_days(conn, game, days):
    # Re-read absolute counts only within changed days, including retroactive
    # changes to an eco birth cohort. Reconcile just their containing months.
    agg = "CASE metric WHEN 'peak' THEN MAX(n) ELSE SUM(n) END"
    for day in days:
        conn.execute(f"""INSERT OR REPLACE INTO game_metric_rollups
            SELECT game,'day',?,metric,{agg} FROM game_metric_bins
            WHERE game=? AND ts>=? AND ts<? AND metric NOT IN ('playing','idle')
            GROUP BY metric""",(day,game,day,day+86400))
    for month in {_month(d) for d in days}:
        conn.execute(f"""INSERT OR REPLACE INTO game_metric_rollups
            SELECT game,'month',?,metric,{agg} FROM game_metric_rollups
            WHERE game=? AND grain='day' AND ts>=? AND ts<? GROUP BY metric""",
            (month,game,month,_next_month(month)))


def collect(conn, *, soup_path=None, sessions_path=None, duel_path=None):
    """Copy changed, absolute aggregate bins; caller commits the destination."""
    paths = {"eco":sessions_path, "duel":duel_path, "turtle_soup":soup_path}
    conn.execute("""CREATE TABLE IF NOT EXISTS game_metric_bins(
        game TEXT NOT NULL,metric TEXT NOT NULL,ts INTEGER NOT NULL,n INTEGER NOT NULL,
        PRIMARY KEY(game,metric,ts)) WITHOUT ROWID""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_game_metric_time ON game_metric_bins(game,ts)")
    conn.execute("""CREATE TABLE IF NOT EXISTS game_metric_rollups(
        game TEXT NOT NULL, grain TEXT NOT NULL, ts INTEGER NOT NULL, metric TEXT NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY(game,grain,ts,metric)) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS game_metric_sources(
        game TEXT PRIMARY KEY,generation TEXT,started INTEGER,rev INTEGER,verified INTEGER,
        error TEXT) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS game_metric_spans(
        game TEXT NOT NULL,id INTEGER NOT NULL,started INTEGER NOT NULL,ended INTEGER,
        PRIMARY KEY(game,id)) WITHOUT ROWID""")
    failures = []
    for game,(env,default) in SOURCES.items():
        path = Path(paths[game] or os.environ.get(env,default))
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as src:
                src.execute("PRAGMA query_only=ON")
                src.execute("BEGIN")
                meta = src.execute("SELECT generation,started FROM stat_game_source WHERE name=? AND version=1",
                                   (game,)).fetchone()
                if not meta:
                    raise ValueError("缺少对应采集版本")
                gen,started = meta
                spans = src.execute("SELECT id,started,ended FROM stat_game_spans ORDER BY id").fetchall()
                if not spans:
                    raise ValueError("未找到统计时段")
                if spans[-1][2] is None:
                    installed = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
                    if any("stat_game_" + t not in installed for t in TRIGGERS[game]):
                        raise ValueError("采集触发器缺失")
                prev = conn.execute("SELECT generation,rev FROM game_metric_sources WHERE game=?", (game,)).fetchone()
                rev = prev[1] if prev and prev[0]==gen else 0
                maximum = src.execute("SELECT COALESCE(MAX(rev),0) FROM stat_game_bins").fetchone()[0]
                if prev and prev[0] and (prev[0]!=gen or rev>maximum):
                    raise ValueError("来源已更换或回档，需核对一致性备份")
                # Read all changed bins from one snapshot before committing its cursor.
                conn.execute("SAVEPOINT game_metric_import")
                try:
                    conn.executemany("INSERT OR REPLACE INTO game_metric_spans VALUES (?,?,?,?)",
                                     ((game, *span) for span in spans))
                    changed_days = set()
                    def changed_bins():
                        for ts,metric,n in src.execute("SELECT ts,metric,n FROM stat_game_bins WHERE rev>?",(rev,)):
                            if ts >= 0:
                                changed_days.add(_day(ts))
                            yield game,metric,ts,n
                    conn.executemany("""INSERT INTO game_metric_bins VALUES (?,?,?,?)
                        ON CONFLICT(game,metric,ts) DO UPDATE SET n=excluded.n""",changed_bins())
                    _roll_changed_days(conn, game, changed_days)
                    conn.execute("INSERT OR REPLACE INTO game_metric_sources VALUES (?,?,?,?,?,NULL)",
                                 (game, gen, started, maximum, int(time.time())))
                except BaseException:
                    conn.execute("ROLLBACK TO game_metric_import")
                    raise
                finally:
                    conn.execute("RELEASE game_metric_import")
        except (OSError, ValueError, sqlite3.Error):
            failures.append(game)
            conn.execute("""INSERT INTO game_metric_sources(game,error) VALUES (?,?)
                ON CONFLICT(game) DO UPDATE SET error=excluded.error""", (game,"来源未就绪或暂时无法同步"))
    return failures


def judge_sample(path, ok, elapsed_ms):
    # No prompts, answers, player or room identifiers cross this boundary.
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=rw",uri=True,timeout=.2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not _enabled(db):
            return
        ts = int(time.time())//60*60
        for key,n in (("judged",1),("judge_failed",int(not ok)),("judge_ms",elapsed_ms)):
            db.execute(_bin("?", "?", "?"),(ts,key,n))


def _range_metrics(conn,game,begin,end):
    """Read complete months/days and only the two partial days of minute bins."""
    earliest = conn.execute("SELECT MIN(ts) FROM game_metric_bins WHERE game=? AND ts>=0",(game,)).fetchone()[0]
    if earliest is None:
        return {}
    cursor = max(begin,earliest)
    parts = []
    while cursor < end:
        if cursor == _month(cursor) and _next_month(cursor) <= end:
            grain,stop = "month",_next_month(cursor)
        elif cursor == _day(cursor) and cursor+86400 <= end:
            grain,stop = "day",cursor+86400
        else:
            grain,stop = "minute",min(end,_day(cursor)+86400)
        if parts and parts[-1][0] == grain:
            parts[-1] = (grain,parts[-1][1],stop)
        else:
            parts.append((grain,cursor,stop))
        cursor = stop
    totals = {}
    for grain,lo,hi in parts:
        table = "game_metric_bins" if grain=="minute" else "game_metric_rollups"
        filt = "" if grain=="minute" else "AND grain=?"
        args = (game,lo,hi) if grain=="minute" else (game,lo,hi,grain)
        for key,n in conn.execute(f"""SELECT metric,CASE metric WHEN 'peak' THEN MAX(n) ELSE SUM(n) END
            FROM {table} WHERE game=? AND ts>=? AND ts<? {filt} GROUP BY metric""",args):
            totals[key] = max(totals.get(key,0),n) if key=="peak" else totals.get(key,0)+n
    return totals


def report(conn, start, end, game):
    """Read only indexed aggregates. All times are UTC epoch seconds."""
    if game not in SOURCES:
        return []
    rows = []
    def add(label,value,detail="",**dimensions):
        rows.append({"label":label,"value":value,"detail":detail,**dimensions})
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='game_metric_sources'").fetchone():
        return [{"label":"专属统计","value":None,"detail":"等待首次采集"}]
    src = conn.execute("SELECT started,verified,error FROM game_metric_sources WHERE game=?", (game,)).fetchone()
    if src is None or src[0] is None:
        return [{"label":"专属统计","value":None,"detail":"来源尚未就绪"}]
    started,verified,error = src
    def stamp(ts):
        return datetime.fromtimestamp(ts,BEIJING).strftime("%Y-%m-%d %H:%M")
    add("统计来源", stamp(verified), "北京时间最近同步；"+(error or "增量记账自 "+stamp(started)))
    # Integer minute buckets. Include each minute by its start. A first,
    # partially covered minute is folded into the coverage note above.
    begin = int(start)//60*60
    finish = min(int(end),verified+1)
    spans = conn.execute("SELECT started,ended FROM game_metric_spans WHERE game=? ORDER BY id", (game,)).fetchall()
    live = any(finish > lo and begin < (hi if hi is not None else verified+1) for lo,hi in spans)
    for i,(_,hi) in enumerate(spans):
        if hi is None:
            continue
        resume = spans[i+1][0] if i+1 < len(spans) else None
        if end>hi and (resume is None or start<resume) and resume!=hi:
            add("采集空窗",stamp(hi)+" — "+(stamp(resume) if resume else "停采中"),"期间仅含可核实的证据")
    if error:
        add("同步状态",None,"来源暂时不可读；已有值截至最近成功同步")
    sums = _range_metrics(conn,game,begin,finish)
    def count(k):
        return sums.get(k,0) if live or k in sums else None
    def percent(k,den):
        return f"{100*count(k)/den:.1f}%" if den and count(k) is not None else None
    if game=="turtle_soup" and start < started:
        add("历史口径","可核实下限","启用前仅回填仍在库的房间；判题耗时及最终失败率自启用后采集")
    if game=="duel" and start < started:
        add("历史口径","可核实下限","启用增量前仅包含有终局证据的旧房，缺少房型或结局的单列")
    if game=="eco":
        opened = count("opened")
        add("新建池塘",opened,"含成功重开")
        add("模拟推进天数",count("days"),"按引擎实际推进")
        add("跨自然日持续游玩率",percent("continued",opened),"所选时段新建池塘中，后续自然日发生有效操作的比例")
        add("人机救灾协作池塘占比",percent("assisted",opened),"所选时段新建池塘中，小机池塘获得绑定人类有效救灾的比例")
    elif game=="turtle_soup":
        add("开局",count("opened"))
        add("通关",count("solved"))
        add("通关率",percent("solved",count("closed")),"通关房间 ÷ 同时段结束房间")
        attempts = count("judged")
        add("AI 判题次数",attempts,"提问及猜底，内部重试合并")
        add("最终服务失败率",percent("judge_failed",attempts))
        add("平均判题耗时",f"{count('judge_ms')/attempts:.0f} ms" if attempts else None)
    else:
        # Terminal times from still-verifiable older rooms may predate rollout.
        if start == 0:  # Only all-time reports can place an undated terminal.
            for k,n in conn.execute("SELECT metric,n FROM game_metric_bins WHERE game='duel' AND ts=-1"):
                sums[k] = sums.get(k,0) + n
        history = any(k.startswith("end.") for k in sums)
        def duel_count(key):
            return sums.get(key,0) if live or history else None
        kinds = {"ordinary":"普通房","invite":"邀请房","unknown":"房型未知"}
        outcomes = {"normal":"正常完赛","resign":"认输","forfeit":"弃权","other":"其他或原因未知"}
        cells = {(k,o):duel_count(f"end.{k}.{o}") for k in kinds for o in outcomes}

        def total(values):
            values = list(values)
            return sum(values) if all(n is not None for n in values) else None

        def cell(k,o,label,n):
            add(label,n,matrix="duel_outcomes",kind=k,outcome=o)

        for k,kind_label in kinds.items():
            for o,outcome_label in outcomes.items():
                cell(k,o,kind_label+" · "+outcome_label,cells[k,o])
            cell(k,"total",kind_label+"合计",total(cells[k,o] for o in outcomes))
        for o,outcome_label in outcomes.items():
            cell("total",o,outcome_label+"合计",total(cells[k,o] for k in kinds))
        cell("total","total","已结束合计",total(cells.values()))
        archives = [duel_count(f"end.{kind}.{status}") for kind in ("ordinary","invite","unknown")
                    for status in ("archive_started","archive_unstarted","archive_unknown")]
        add("超时归档",total(archives),"含未开局的超时房")
        for key,label in (("archive_unstarted","其中未开局"),("archive_started","其中已开局"),
                          ("archive_unknown","其中开局状态未知")):
            add(label,total(duel_count(f"end.{kind}.{key}") for kind in kinds))
        undated = conn.execute("""SELECT SUM(n) FROM game_metric_bins
            WHERE game='duel' AND ts=-1""").fetchone()[0]
        if undated:
            add("终局时间未知",undated,"已包含在全部历史合计" if start==0 else "全历史已核实，不分配到所选时段")
        def last(metric,until):
            row = conn.execute("""SELECT n FROM game_metric_bins WHERE game='duel' AND metric=?
                AND ts<? ORDER BY ts DESC LIMIT 1""",(metric,until)).fetchone()
            return row[0] if row else None
        at_end = any(finish>lo and (hi is None or finish<=hi) for lo,hi in spans)
        add("期末进行中",last("playing",finish) if at_end else None)
        add("期末未开局",last("idle",finish) if at_end else None,"等待、待确认或仅建房")
        peak = sums.get("peak")
        values = [n for n in (peak,last("playing",begin)) if n is not None]
        add("最高同时活跃房数",max(values) if values and live else None,"进行中且已有动作；状态变化时同事务计数")
    return rows

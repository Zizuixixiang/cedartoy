"""Operational counters for the private statistics DB. Never enqueue request bodies.

Producers only publish numeric intervals to a bounded in-process queue. The
scheduled collector owns DDL and rollups; a request never waits for SQLite.
"""
import atexit
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
from importlib import import_module
import logging
import math
import os
from pathlib import Path
import platform
import queue
import sqlite3
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
BJT = timezone(timedelta(hours=8))
US = 1_000_000
MIN = 60 * US
# Covers the longest configured continuous Duel wait (1 h) and writer retries.
OVERLAP_SECONDS = 7200
HOP = 'X-CedarToy-Statistics-Hop'
OUTCOME = 'X-CedarToy-Statistics-OK'
logger = logging.getLogger(__name__)
_current = ContextVar('statistics_tool_call', default=None)
_pending = queue.Queue(maxsize=32768)
_worker_lock = threading.Lock()
_worker = None
_stop = object()
_lost = Counter()
_loss_lock = threading.Lock()

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tech_intervals(
        id INTEGER PRIMARY KEY AUTOINCREMENT, a INTEGER NOT NULL, b INTEGER NOT NULL,
        wa INTEGER, wb INTEGER, ok INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS tech_interval_end ON tech_intervals(b)",
    "CREATE TABLE IF NOT EXISTS tech_mcp_loss(ts INTEGER PRIMARY KEY, n INTEGER)",
    "CREATE TABLE IF NOT EXISTS tech_host_gaps(a INTEGER PRIMARY KEY, b INTEGER)",
    """CREATE TABLE IF NOT EXISTS tech_clock(
        metric TEXT PRIMARY KEY, cursor INTEGER NOT NULL, first REAL, last REAL, origin TEXT) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS tech_latency(
        ts INTEGER, day INTEGER, wait INTEGER, bucket INTEGER, n INTEGER NOT NULL,
        ok INTEGER NOT NULL, us INTEGER NOT NULL,
        PRIMARY KEY(day,ts,wait,bucket)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS tech_peaks(
        ts INTEGER, day INTEGER, qps INTEGER, concurrent INTEGER, waiting INTEGER,
        PRIMARY KEY(day,ts)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS tech_models(
        ts INTEGER, day INTEGER, n INTEGER, failed INTEGER, input INTEGER, output INTEGER,
        missing_usage INTEGER, known TEXT, estimated TEXT, unpriced INTEGER, unknown INTEGER,
        PRIMARY KEY(day,ts)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS tech_preprice(
        ts INTEGER, day INTEGER, tariff BLOB, n INTEGER, input INTEGER, output INTEGER,
        cache INTEGER, version INTEGER, estimate TEXT, PRIMARY KEY(day,ts,tariff)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS tech_preprice_tariff ON tech_preprice(tariff,version)",
    "CREATE TABLE IF NOT EXISTS tech_tariffs(tariff BLOB PRIMARY KEY, version INTEGER) WITHOUT ROWID",
    """CREATE TABLE IF NOT EXISTS tech_switch(
        ts INTEGER, day INTEGER, n INTEGER, recovered INTEGER, PRIMARY KEY(day,ts)) WITHOUT ROWID""",
    "CREATE TABLE IF NOT EXISTS tech_host_daily(ts INTEGER PRIMARY KEY, cpu REAL, used INTEGER)",
    """CREATE TABLE IF NOT EXISTS tech_host(
        ts INTEGER PRIMARY KEY, cpu REAL, used INTEGER, cores INTEGER, total INTEGER, arch TEXT)""",
)

def init(conn):
    for statement in SCHEMA:
        conn.execute(statement)


def _path():
    return Path(os.getenv('STATISTICS_DB', ROOT / 'data/statistics.db'))


def hop_proof(secret):
    return hmac.new(secret.encode(), b'CedarToy/MCP/statistics-hop/v1', hashlib.sha256).hexdigest()


def forwarded(headers, peer, secret):
    candidate = headers.get(HOP, '')
    return bool(secret and peer in ('::1', '127.0.0.1') and isinstance(candidate, str)
                and candidate.isascii() and hmac.compare_digest(candidate, hop_proof(secret)))


def succeeded(body):
    return (isinstance(body, dict) and 'error' not in body and
            isinstance(body.get('result'), dict) and not body['result'].get('isError'))


class Call:
    def __init__(self):
        self.a = time.time_ns() // 1000
        self.clock = time.monotonic_ns()
        self.wa = self.wb = None
        self.ok = False

    def now(self):
        return self.a + max(1, (time.monotonic_ns() - self.clock) // 1000)

    def finish(self, completed):
        end = self.now()
        submit((self.a, end, self.wa, self.wb or (end if self.wa else None), int(completed and self.ok)))


@contextmanager
def measuring_wait(enabled):
    call = _current.get() if enabled else None
    if call is not None:
        call.wa = call.now()
    try:
        yield
    finally:
        if call is not None:
            call.wb = call.now()


def isolated_game_call(payload):
    params = payload.get("params") if isinstance(payload, dict) else None
    if not isinstance(params, dict) or params.get("name") not in ("play", "get_guide"):
        return False
    args = params.get("arguments")
    return isinstance(args, dict) and args.get("game") == "kline_tea"


def begin():
    call = Call()
    return call, _current.set(call)


def end(pair, completed):
    call, token = pair
    _current.reset(token)
    call.finish(completed)


def answer(body):
    call = _current.get()
    if call is not None:
        call.ok = succeeded(body)


class EdgeTracking:
    """Own the external request until its final ASGI send (including long waits)."""
    def __init__(self, app, *, candidate):
        self.app = app
        self.candidate = candidate

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('method') != 'POST' or not self.candidate(scope['path']):
            return await self.app(scope, receive, send)
        pair = begin()
        scope['statistics_call'] = pair[0]
        status = 0
        delivered = False

        async def observe(message):
            nonlocal delivered, status
            await send(message)
            if message['type'] == 'http.response.start':
                status = message['status']
            elif message['type'] == 'http.response.body' and not message.get('more_body'):
                delivered = True
        try:
            return await self.app(scope, receive, observe)
        finally:
            if scope.get('measure_tool'):
                end(pair, 200 <= status < 300 and delivered)
            else:
                _current.reset(pair[1])


def _flush(batch):
    with _loss_lock:
        losses = dict(_lost)
    uri = _path().resolve().as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as db, db:
        db.executemany('INSERT INTO tech_intervals(a,b,wa,wb,ok) VALUES (?,?,?,?,?)', batch)
        db.executemany("""INSERT INTO tech_mcp_loss VALUES(?,?)
            ON CONFLICT(ts) DO UPDATE SET n=n+excluded.n""", losses.items())
    with _loss_lock:
        for ts, n in losses.items():
            _lost[ts] -= n
            if not _lost[ts]:
                del _lost[ts]


def _record_loss(batch):
    with _loss_lock:
        for interval in batch:
            _lost[interval[0] // MIN * 60] += 1


def _write_loop():
    while True:
        item = _pending.get()
        if item is _stop:
            return
        batch = [item]
        # Bounded coalescing on the writer, never on a request thread.
        time.sleep(0.05)
        stop = False
        while len(batch) < 1000:
            try:
                item = _pending.get_nowait()
            except queue.Empty:
                break
            if item is _stop:
                stop = True
                break
            batch.append(item)
        for _ in range(10):
            try:
                _flush(batch)
                break
            except (OSError, sqlite3.Error):
                time.sleep(0.25)
        else:
            _record_loss(batch)
            logger.warning('Statistics writer unavailable; %d MCP intervals omitted', len(batch))
        if stop:
            return


def submit(interval):
    global _worker
    try:
        with _worker_lock:
            if _worker is None or not _worker.is_alive():
                _worker = threading.Thread(target=_write_loop, name='statistics-writer', daemon=True)
                _worker.start()
        _pending.put_nowait(interval)
    except (queue.Full, RuntimeError):
        _record_loss([interval])


@atexit.register
def _drain():
    if _worker and _worker.is_alive():
        try:
            _pending.put(_stop, timeout=0.1)
            _worker.join(2)
        except queue.Full:
            pass


def _day(ts):
    return (int(ts) + 28800) // 86400 * 86400 - 28800


def _points(ts):
    return ((int(ts) // 60 * 60, 0), (_day(ts), 1))


def _segments(start, end):
    # Whole stored minutes. Daily totals replace full Beijing days.
    left, right = int(start) // 60 * 60, int(end) // 60 * 60
    first = min(right, left if left == _day(left) else _day(left) + 86400)
    last = max(first, _day(right))
    return [(d, a, b) for d, a, b in [(0, left, first), (1, first, last), (0, last, right)] if b > a]


def _bucket(us):
    # Exact nearest-rank percentile of millisecond-resolution samples.
    return max(1, (us + 999) // 1000)


def _mark(conn, metric, cursor, first, last, origin):
    conn.execute("""INSERT INTO tech_clock VALUES(?,?,?,?,?) ON CONFLICT(metric) DO UPDATE SET
        cursor=excluded.cursor,first=MIN(tech_clock.first,excluded.first),last=excluded.last,
        origin=excluded.origin""", (metric, cursor, first, last, origin))


def _existing(conn, metric):
    return conn.execute('SELECT cursor, first, last, origin FROM tech_clock WHERE metric=?', (metric,)).fetchone()


def _roll_calls(conn, now):
    prev = _existing(conn, 'mcp')
    cursor = prev[0] if prev else 0
    dirty = set()
    first = None
    latency = defaultdict(lambda: [0, 0, 0])
    for seq, a, b, wa, wb, ok in conn.execute(
            'SELECT id,a,b,wa,wb,ok FROM tech_intervals WHERE id>? ORDER BY id', (cursor,)):
        cursor = seq
        first = a if first is None else min(first, a)
        us = max(0, b-a)
        for ts, day in _points(a // US):
            cell = latency[ts, day, int(wa is not None), _bucket(us)]
            cell[0] += 1
            cell[1] += ok
            cell[2] += us
        dirty.update(range(a // MIN, max(a, b-1) // MIN + 1))
    peaks_to_save = []
    # Merge starts/ends across *all* ingress processes, including requests that
    # span minute boundaries. Recompute only hours touched by a new completion.
    for hour in sorted({m // 60 for m in dirty}):
        start = hour * 3600 * US
        stop = start + 3600 * US
        pulses = defaultdict(lambda: [0, 0])
        qps = Counter()
        for a, b, wa, wb in conn.execute("""SELECT a,b,wa,wb FROM tech_intervals
                WHERE b>? AND a<?""", (start, stop)):
            if a >= start:
                qps[a // US] += 1
            pulses[max(start, a)][0] += 1
            pulses[min(b, stop)][0] -= 1
            if wa is not None and wb > start and wa < stop:
                pulses[max(start, wa)][1] += 1
                pulses[min(stop, wb)][1] -= 1
        minute_peaks = defaultdict(lambda: [0, 0, 0])
        for second, count in qps.items():
            minute = second // 60
            minute_peaks[minute][0] = max(minute_peaks[minute][0], count)
        active = waiting = 0
        # Include held intervals at the start of each successive minute.
        for minute in range(60):
            pulses[start + minute * MIN]
        for instant, (delta, wait_delta) in sorted(pulses.items()):
            active += delta
            waiting += wait_delta
            if instant < stop:
                peaks = minute_peaks[instant // MIN]
                peaks[1] = max(peaks[1], active)
                peaks[2] = max(peaks[2], waiting)
        for minute in dirty.intersection(minute_peaks):
            for ts, day in _points(minute * 60):
                peaks_to_save.append((ts, day, *minute_peaks[minute]))
    # Finish the snapshot reads and peak calculations before taking a write lock.
    conn.executemany("""INSERT INTO tech_latency VALUES(?,?,?,?,?,?,?) ON CONFLICT(day,ts,wait,bucket)
        DO UPDATE SET n=n+excluded.n,ok=ok+excluded.ok,us=us+excluded.us""",
        ((*key, *value) for key, value in latency.items()))
    conn.executemany("""INSERT INTO tech_peaks VALUES(?,?,?,?,?) ON CONFLICT(day,ts)
        DO UPDATE SET qps=MAX(qps,excluded.qps),concurrent=MAX(concurrent,excluded.concurrent),
        waiting=MAX(waiting,excluded.waiting)""", peaks_to_save)
    if first is not None or prev:
        _mark(conn, 'mcp', cursor, first // US if first is not None else now, now, 'outer-rpc-v1')
    conn.execute('DELETE FROM tech_intervals WHERE id<=? AND b<?', (cursor, (now - OVERLAP_SECONDS) * US))


def _tariff_key(cid, model):
    # Only a join key for a price rule, never a provider name, URL or credential.
    return hashlib.sha256(f'{cid}:{model}'.encode()).digest()


def _reprice(conn, src, pending):
    billing = import_module('turtle-soup.backend.api_costs')
    conn.executemany("""INSERT INTO tech_preprice VALUES(?,?,?,?,?,?,?,-1,NULL)
        ON CONFLICT(day,ts,tariff) DO UPDATE SET n=n+excluded.n,input=input+excluded.input,
        output=output+excluded.output,cache=cache+excluded.cache,version=-1""",
        ((*key,*value) for key,value in pending.items()))
    # Same exact-model rule and billing calculator as the dedicated fee page.
    # Normal ticks revisit only new aggregate usage. A changed tariff updates
    # the remaining unpriced workload for its own model, including deleted events.
    for (cid, model), (version, rule) in billing._latest_prices(src).items():
        key = _tariff_key(cid, model)
        previous = conn.execute('SELECT version FROM tech_tariffs WHERE tariff=?',(key,)).fetchone()
        changed = not previous or previous[0] != version
        where = 'tariff=?' if changed else 'tariff=? AND version=-1'
        rows = conn.execute(f'SELECT day,ts,n,input,output,cache FROM tech_preprice WHERE {where}', (key,)).fetchall()
        for day, ts, n, inp, out, cache in rows:
            cost, _ = billing.calculate(rule,(inp,out,cache,None),True)
            if rule['mode'] == 'request' and cost is not None:
                cost = str(Decimal(cost) * n)
            conn.execute('UPDATE tech_preprice SET version=?,estimate=? WHERE day=? AND ts=? AND tariff=?',
                         (version, cost, day, ts, key))
        if changed:
            conn.execute('INSERT OR REPLACE INTO tech_tariffs VALUES(?,?)', (key,version))


def _roll_models(conn, cost_path, now):
    uri = Path(cost_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as src:
        src.row_factory = sqlite3.Row
        src.execute('PRAGMA query_only=ON')
        src.execute('BEGIN')
        prev = _existing(conn, 'model')
        cursor = prev[0] if prev else 0
        empty_source = False
        if prev and cursor:
            anchor = src.execute('SELECT id FROM events WHERE rowid=?', (cursor,)).fetchone()
            if not anchor or anchor[0] != prev[3]:
                relocated = src.execute('SELECT rowid FROM events WHERE id=?', (prev[3],)).fetchone()
                if relocated:
                    cursor = relocated[0]   # e.g. a VACUUM rebuilt the source.
                else:
                    earliest = src.execute('SELECT MIN(started) FROM events').fetchone()[0]
                    if earliest is None:
                        empty_source = True  # Keep old coverage and aggregate data.
                    elif earliest >= prev[2]:
                        cursor = 0           # A fresh, disjoint generation.
                    else:
                        raise ValueError('模型费用账本检查点不匹配')
        first, last_id = None, prev[3] if prev else ''
        groups, pending_prices = {}, {}
        for seq, eid, started, status, inp, out, amount, state, http, price, cache, cid, model in src.execute("""
                SELECT rowid,id,started,status,input_tokens,output_tokens,cost,cost_state,http_status,
                       price_snapshot IS NOT NULL,cache_tokens,config_id,model
                FROM events WHERE rowid>? ORDER BY rowid""", (cursor,)):
            cursor, last_id = seq, eid
            first = started if first is None else min(first, started)
            for key in _points(started):
                group = groups.setdefault(key, [0, 0, 0, 0, 0, Decimal(0), Decimal(0), 0, 0])
                group[0] += 1
                group[1] += status == 'failed'
                group[2] += inp or 0
                group[3] += out or 0
                group[4] += inp is None or out is None
                if state in ('known', 'estimated'):
                    group[5 if state == 'known' else 6] += Decimal(amount)
                group[7] += http is not None and 200 <= http < 300 and not price
                group[8] += state == 'unknown'
                if (state == 'unknown' and not price and http is not None and 200 <= http < 300
                        and inp is not None and out is not None and cache is not None):
                    use = pending_prices.setdefault((*key,_tariff_key(cid,model)),[0,0,0,0])
                    use[0] += 1
                    use[1] += inp
                    use[2] += out
                    use[3] += cache
        conn.create_function('tech_decimal_add', 2, lambda a, b: str(Decimal(a) + Decimal(b)))
        conn.executemany("""INSERT INTO tech_models VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(day,ts) DO UPDATE SET n=n+excluded.n,failed=failed+excluded.failed,
            input=input+excluded.input,output=output+excluded.output,missing_usage=missing_usage+excluded.missing_usage,
            known=tech_decimal_add(known,excluded.known),estimated=tech_decimal_add(estimated,excluded.estimated),
            unpriced=unpriced+excluded.unpriced,unknown=unknown+excluded.unknown""",
            ((*key, *value[:5], str(value[5]), str(value[6]), *value[7:]) for key, value in groups.items()))
        _reprice(conn, src, pending_prices)
        if not empty_source and (cursor or prev):
            _mark(conn, 'model', cursor, now if first is None else first, now, last_id)
        if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pool_switch_counts'").fetchone():
            prev_switch = _existing(conn, 'switch')
            since = prev_switch[0] if prev_switch else -1
            high = src.execute('SELECT MAX(revision) FROM pool_switch_counts').fetchone()[0]
            if high is not None and high < since:
                earliest = src.execute('SELECT MIN(minute) FROM pool_switch_counts').fetchone()[0]
                if earliest < prev_switch[2]:
                    raise ValueError('渠道切换检查点不匹配')
                since = -1
            switches = src.execute('''SELECT minute,attempts,recovered,revision FROM pool_switch_counts
                                      WHERE revision>? ORDER BY revision''', (since,))
            first_switch = now
            for ts, n, recovered, revision in switches:
                first_switch = min(ts, first_switch)
                since = revision
                old = conn.execute('SELECT n,recovered FROM tech_switch WHERE day=0 AND ts=?',(ts,)).fetchone() or (0,0)
                conn.execute('INSERT OR REPLACE INTO tech_switch VALUES(?,0,?,?)',(ts,n,recovered))
                conn.execute('''INSERT INTO tech_switch VALUES(?,1,?,?) ON CONFLICT(day,ts)
                                DO UPDATE SET n=n+excluded.n,recovered=recovered+excluded.recovered''',
                             (_day(ts), n-old[0], recovered-old[1]))
            _mark(conn, 'switch', since, first_switch, now, 'pool-switch-v1')


def _host_sample(conn, now):
    # Peak CPU = maximum busy fraction between consecutive cron samples.
    with open('/proc/stat') as f:
        cpu = [int(v) for v in f.readline().split()[1:9]]
    with open('/proc/meminfo') as f:
        mem = {k: int(v.split()[0]) for k, v in (s.split(':') for s in f)}
    total, idle = sum(cpu), cpu[3]+cpu[4]
    prev = _existing(conn, 'host')
    busy = None
    interrupted = prev and now - prev[2] > 600
    if interrupted:
        conn.execute('INSERT OR IGNORE INTO tech_host_gaps VALUES(?,?)',(int(prev[2]),int(now)))
    if prev and not interrupted and total > prev[0] and idle >= int(prev[3]):
        busy = max(0.0, min(100.0, 100 * (1 - (idle-int(prev[3])) / (total-prev[0]))))
    conn.execute("""INSERT INTO tech_host VALUES(?,?,?,?,?,?) ON CONFLICT(ts)
        DO UPDATE SET cpu=CASE WHEN cpu IS NULL THEN excluded.cpu WHEN excluded.cpu IS NULL THEN cpu
                      ELSE MAX(cpu,excluded.cpu) END,used=MAX(used,excluded.used),
                      cores=excluded.cores,total=excluded.total,arch=excluded.arch""",
        (int(now)//60*60, busy, (mem['MemTotal']-mem['MemAvailable'])*1024, os.cpu_count(),
         mem['MemTotal']*1024, platform.machine()))
    conn.execute('''INSERT INTO tech_host_daily VALUES(?,?,?) ON CONFLICT(ts) DO UPDATE SET
        cpu=CASE WHEN cpu IS NULL THEN excluded.cpu WHEN excluded.cpu IS NULL THEN cpu
                 ELSE MAX(cpu,excluded.cpu) END, used=MAX(used,excluded.used)''',
        (_day(now),busy,(mem['MemTotal']-mem['MemAvailable'])*1024))
    _mark(conn, 'host', total, now, now, str(idle))


def _is_lock_conflict(exc):
    code = getattr(exc, 'sqlite_errorcode', None)
    if code is not None:
        return (code & 0xff) in (5, 6)  # SQLITE_BUSY (including BUSY_SNAPSHOT) / SQLITE_LOCKED
    # Python 3.10 does not expose SQLite result codes.
    message = str(exc).split(':', 1)[0]
    return message in ('database is locked', 'database is busy', 'database table is locked',
                       'database schema is locked')


@contextmanager
def _source_transaction(conn):
    conn.execute('SAVEPOINT tech_source')
    try:
        yield
        conn.execute('RELEASE tech_source')
    except BaseException:
        # ROLLBACK TO alone retains the read snapshot. RELEASE ends the
        # transaction when this savepoint is outermost (the scheduled path).
        conn.execute('ROLLBACK TO tech_source')
        conn.execute('RELEASE tech_source')
        raise


def _collect_source(conn, collector):
    # Never end a transaction owned by our caller. Its snapshot can only
    # be refreshed by that caller, so retry only an outermost savepoint.
    delays = () if conn.in_transaction else (0.02, 0.05)
    for attempt in range(len(delays) + 1):
        try:
            with _source_transaction(conn):
                collector()
            return
        except sqlite3.OperationalError as exc:
            if attempt == len(delays) or not _is_lock_conflict(exc):
                raise
            time.sleep(delays[attempt])


def collect(conn, *, cost_path=None, now=None):
    """Commit each source independently or nest within a caller-owned transaction."""
    init(conn)
    now = time.time() if now is None else now
    errors = {}
    timeout = conn.execute('PRAGMA busy_timeout').fetchone()[0]
    conn.execute(f'PRAGMA busy_timeout={min(timeout, 200)}')
    try:
        for name, collector in [('mcp', lambda: _roll_calls(conn, now)),
                                ('models', lambda: _roll_models(conn, cost_path or os.getenv('API_COST_DB', ROOT/'data/api_costs.db'), now)),
                                ('host', lambda: _host_sample(conn, now))]:
            try:
                _collect_source(conn, collector)
            except (OSError, sqlite3.Error, ValueError, ArithmeticError) as exc:
                errors[name] = type(exc).__name__
                logger.warning('Statistics collector %s unavailable (%s)', name, errors[name])
    finally:
        conn.execute(f'PRAGMA busy_timeout={timeout}')
    return errors


def _date(ts):
    return datetime.fromtimestamp(ts, BJT).strftime('%Y-%m-%d %H:%M')


def _coverage(conn, metric, start, end):
    row = _existing(conn, metric)
    if not row or end <= row[1] or start > row[2]:
        return None
    return f'可核实自 {_date(row[1])}，采集至 {_date(row[2])}'


def _period_rows(conn, table, fields, start, end, suffix=''):
    for day, a, b in _segments(start, end):
        yield from conn.execute(f'SELECT {fields} FROM {table} WHERE day=? AND ts>=? AND ts<? {suffix}', (day, a, b))


def wait_peak(conn, start, end):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='tech_peaks'").fetchone():
        return None
    if not _coverage(conn, 'mcp', start, end):
        return None
    return max((r[0] or 0 for r in _period_rows(conn, 'tech_peaks', 'MAX(waiting)', start, end)), default=0)


def report(conn, start, end):
    """All fields are aggregate values; null means no coverage or denominator."""
    rows = []
    group = 'MCP 工具'
    def add(label, value, detail):
        rows.append(dict(group=group, label=label, value=value, detail=detail or '所选范围暂无采集数据'))
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='tech_clock'").fetchone():
        for group, label in (('MCP 工具','MCP 工具调用'), ('模型调用','模型调用'), ('服务器','服务器配置')):
            add(label, None, None)
        return rows
    coverage = _coverage(conn, 'mcp', start, end)
    hist = [Counter(), Counter()]
    total = [0, 0]
    duration = [0, 0]
    ok = 0
    for w, bucket, n, successes, us in _period_rows(conn, 'tech_latency',
            'wait,bucket,SUM(n),SUM(ok),SUM(us)', start, end, 'GROUP BY wait,bucket'):
        total[w] += n
        ok += successes
        duration[w] += us
        hist[w][bucket] += n
    def ratio(a, b):
        return f'{100*a/b:.2f}%' if b else None
    calls = sum(total)
    lost = conn.execute('SELECT SUM(n) FROM tech_mcp_loss WHERE ts>=? AND ts<?',
                        (int(start)//60*60, int(end)//60*60)).fetchone()[0]
    if lost:
        coverage = (coverage or '所选范围') + f'；队列或磁盘丢失 {lost} 次，以下为已观测值'
    add('MCP 工具调用', calls if coverage and (calls or not lost) else None, coverage)
    add('工具成功率', ratio(ok, calls), '成功回包 / 外部工具调用')
    peaks = list(_period_rows(conn, 'tech_peaks', 'MAX(qps),MAX(concurrent),MAX(waiting)', start, end))
    for i, label in enumerate(('峰值 QPS', '最大并发调用', '双弈并发挂等峰值')):
        add(label, max((r[i] or 0 for r in peaks), default=0) if coverage else None, coverage)
    for w, name in enumerate(('普通处理', '双弈挂等')):
        target = math.ceil(total[w] * 0.95)
        upper = None
        for bucket, count in sorted(hist[w].items()):
            target -= count
            if target <= 0:
                upper = bucket
                break
        add(name+'平均耗时', f'{duration[w]/total[w]/1000:.1f} ms' if total[w] else None, '完整外部调用耗时')
        add(name+' P95', f'{upper} ms' if upper is not None else None, '逐次耗时向上取整到毫秒，按所选范围合并分布后取第 95 百分位')
    group = '模型调用'
    coverage = _coverage(conn, 'model', start, end)
    counts = [0]*7
    costs = [Decimal(0), Decimal(0)]
    for r in _period_rows(conn, 'tech_models', 'n,failed,input,output,missing_usage,unpriced,unknown,known,estimated', start, end):
        for i in range(7):
            counts[i] += r[i]
        for i in range(2):
            costs[i] += Decimal(r[7+i])
    for n, estimate in _period_rows(conn, 'tech_preprice','n,estimate',start,end):
        if estimate is not None:
            counts[5] -= n
            counts[6] -= n
            costs[1] += Decimal(estimate)
    add('模型调用', counts[0] if coverage else None, coverage)
    add('模型失败率', ratio(counts[1], counts[0]), '按费用账本实际 HTTP 尝试')
    for i, label in ((2,'输入 Token'), (3,'输出 Token')):
        add(label, counts[i] if coverage and (not counts[4] or counts[i]) else None,
            f'已上报用量；{counts[4]} 次缺少完整用量' if coverage else None)
    for i, label in enumerate(('已知费用', '估算费用')):
        note = '调用时费率快照' if i == 0 else '含参考费率及后补单价估算'
        add(label, f'¥{costs[i]:.6f}' if coverage else None, note)
    add('缺价调用', counts[5] if coverage else None, 'HTTP 2xx 且缺少费率快照')
    add('金额未知调用', counts[6] if coverage else None, '含缺价、缺用量及未确认计费的失败请求')
    switch = list(_period_rows(conn,'tech_switch','SUM(recovered),SUM(n)',start,end))
    a, b = (sum(row[i] or 0 for row in switch) for i in (0,1))
    add('渠道切换成功率', ratio(a,b), f'{a or 0} / {b or 0} 次已切换渠道的请求' if _coverage(conn,'switch',start,end) else None)
    group = '服务器'
    host = conn.execute('SELECT cores,total,arch FROM tech_host WHERE ts>=? AND ts<? ORDER BY ts DESC LIMIT 1',
                        (int(start)//60*60, int(end)//60*60)).fetchone()
    host_peaks = []
    for day, lo, hi in _segments(start,end):
        table = 'tech_host_daily' if day else 'tech_host'
        host_peaks.append(conn.execute(f'SELECT MAX(cpu),MAX(used) FROM {table} WHERE ts>=? AND ts<?',(lo,hi)).fetchone())
    cpu, used = (max((row[i] for row in host_peaks if row[i] is not None),default=None) for i in (0,1))
    add('服务器配置', f'{host[2]} · {host[0]} 逻辑核 · {host[1]/2**30:.1f} GiB' if host else None, '所选范围最近一次采样')
    gaps = conn.execute('SELECT COUNT(*) FROM tech_host_gaps WHERE a<? AND b>?', (end,start)).fetchone()[0]
    sample_note = f'；范围内有 {gaps} 段采样中断' if gaps else ''
    add('CPU 采样峰值', f'{cpu:.1f}%' if cpu is not None else None, '相邻定时采样的整机忙碌率'+sample_note)
    add('内存采样峰值', f'{used/2**30:.2f} GiB' if used is not None else None, '总内存减 MemAvailable'+sample_note)
    return rows

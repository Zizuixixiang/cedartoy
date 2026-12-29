import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import duel_async_gateway as edge
from cedar_backend import statistics_tech as tech


class TechRollupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(Path(self.tmp.name) / 'stats.db')
        self.addCleanup(self.db.close)
        tech.init(self.db)
        self.costs = Path(self.tmp.name) / 'cost.db'
        import_module('turtle-soup.backend.api_costs').initialize(self.costs)
        self.midnight = tech._day(1_780_000_000)

    def summary(self, a, b):
        return {r['label']: r['value'] for r in tech.report(self.db, a, b)}

    def test_cross_midnight_exact_overlap_and_rerun_after_cleanup(self):
        t = self.midnight
        us = tech.US
        def at(offset):
            return int((t + offset)*us)
        self.db.executemany('INSERT INTO tech_intervals(a,b,wa,wb,ok) VALUES(?,?,?,?,?)', [
            (at(-.9), at(1), at(-.8), at(.8), 1),
            (at(-.7), at(-.5), None, None, 0),
            (at(-.5), at(1.3), at(-.3), at(1.2), 1),
        ])
        self.assertEqual(tech.collect(self.db, cost_path=self.costs, now=t+120), {})
        result = self.summary(t-86400, t+86400)
        self.assertEqual(result['MCP 工具调用'], 3)
        self.assertEqual(result['峰值 QPS'], 3)
        self.assertEqual(result['最大并发调用'], 2)
        self.assertEqual(result['双弈并发挂等峰值'], 2)
        self.assertEqual(result['工具成功率'], '66.67%')
        self.assertEqual(result['普通处理 P95'], '200 ms')
        self.assertEqual(result['双弈挂等 P95'], '1900 ms')
        self.assertEqual(result['双弈挂等平均耗时'], '1850.0 ms')
        nextday = self.summary(t, t+60)
        self.assertEqual(nextday['MCP 工具调用'], 0)
        self.assertEqual(nextday['最大并发调用'], 2)
        self.assertEqual(tech.wait_peak(self.db,t,t+60), 2)
        tech.collect(self.db,cost_path=self.costs,now=t+24*3600)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM tech_intervals').fetchone()[0], 0)
        self.assertEqual(self.summary(t-86400, t+86400)['双弈挂等 P95'], '1900 ms')

    def test_cost_checkpoints_partial_usage_price_and_switches(self):
        t = self.midnight
        with sqlite3.connect(self.costs) as ledger:
            ledger.executemany("""INSERT INTO events
                (id,started,config_id,name,model,purpose,status,http_status,input_tokens,output_tokens,
                 price_snapshot,cost,cost_state) VALUES (?,?,1,'private-name','private-model','soup',?,?,?,?,?,?,?)""",
                [('a', t+1, 'success', 200, 10, 20, '{}', '0.12', 'known'),
                 ('b', t+2, 'failed', 200, 3, 5, '{}', '0.034', 'estimated'),
                 ('c', t+3, 'success', 200, None, None, None, None, 'unknown')])
            ledger.execute('INSERT INTO pool_switch_counts VALUES(?,3,2,1)', (t,))
        for _ in range(2):
            self.assertFalse(tech.collect(self.db, cost_path=self.costs, now=t+60))
        result = self.summary(t, t+60)
        self.assertIsNone(result['MCP 工具调用'])
        self.assertEqual(result['模型调用'], 3)
        self.assertEqual(result['模型失败率'], '33.33%')
        self.assertEqual((result['输入 Token'],result['输出 Token']), (13,25))
        self.assertEqual((result['已知费用'],result['估算费用']), ('¥0.120000','¥0.034000'))
        self.assertEqual(result['缺价调用'], 1)
        self.assertEqual(result['渠道切换成功率'], '66.67%')
        self.assertNotIn('private-', json.dumps(tech.report(self.db,t,t+60)))
        self.assertIsNone(self.summary(t-86400,t)['模型调用'])
        # Delayed writer commits into an old minute after previous cron runs.
        tech.collect(self.db,cost_path=self.costs,now=t+86400)
        with sqlite3.connect(self.costs) as ledger:
            ledger.execute('UPDATE pool_switch_counts SET attempts=4,recovered=3,revision=2')
            ledger.execute('DELETE FROM events')
        tech.collect(self.db,cost_path=self.costs,now=t+86460)
        self.assertEqual(self.summary(t,t+60)['渠道切换成功率'],'75.00%')
        self.assertEqual(self.summary(t,t+60)['模型调用'],3)
        errors = tech.collect(self.db,cost_path=self.costs.with_name('absent'),now=t+120)
        self.assertIn('models', errors)
        self.assertFalse(self.costs.with_name('absent').exists())
        self.assertEqual(self.summary(t,t+60)['模型调用'],3)

    def test_late_tariff_reprices_aggregate_using_fee_page_rule(self):
        t = self.midnight
        with sqlite3.connect(self.costs) as src:
            src.executemany('''INSERT INTO events
                (id,started,config_id,name,model,purpose,status,http_status,input_tokens,output_tokens,
                 cache_tokens,cost_state) VALUES(?,?,1,'test','exact','soup','success',200,1000,200,400,'unknown')''',
                 [('first',t+1),('second',t+2)])
        tech.collect(self.db,cost_path=self.costs,now=t+60)
        before = self.summary(t,t+60)
        self.assertEqual(before['缺价调用'],2)
        with sqlite3.connect(self.costs) as src:
            src.execute("INSERT INTO prices(config_id,model,effective,source,rule) VALUES(1,'exact',?,'user',?)", (t+61,json.dumps({'mode':'request','per_request':'0.125'})))
        for _ in range(2):
            tech.collect(self.db,cost_path=self.costs,now=t+120)
            after = self.summary(t,t+60)
            self.assertEqual(after['估算费用'],'¥0.250000')
            self.assertEqual(after['缺价调用'],0)
            self.assertEqual(after['金额未知调用'],0)
        with sqlite3.connect(self.costs) as src:
            src.execute('DELETE FROM events')
            src.execute("INSERT INTO prices(config_id,model,effective,source,rule) VALUES(1,'exact',?,'user',?)",
                        (t+121,json.dumps({'mode':'tokens','input':'2','output':'3','cache':'1'})))
        tech.collect(self.db,cost_path=self.costs,now=t+180)
        self.assertEqual(self.summary(t,t+60)['估算费用'],'¥0.004400')

    def test_disk_loss_minute_and_cpu_gap(self):
        t = self.midnight
        state = self.tmp.name + '/writer.db'
        with sqlite3.connect(state) as writer:
            tech.init(writer)
        interval = (t*tech.US,t*tech.US+1000,None,None,1)
        with patch.object(tech,'_path',return_value=Path(state)), patch.object(tech,'_lost',tech.Counter()):
            tech._record_loss([interval])
            tech._flush([interval])
            tech._flush([])
        with sqlite3.connect(state) as writer:
            tech.collect(writer,cost_path=self.costs,now=t+60)
            rows=tech.report(writer,t,t+120)
            note=next(row['detail'] for row in rows if row['label']=='MCP 工具调用')
            self.assertIn('丢失 1 次',note)
            self.assertIsNone(next(row['value'] for row in rows if row['label']=='CPU 采样峰值'))
            tech.collect(writer,cost_path=self.costs,now=t+3600)
            self.assertEqual(writer.execute('SELECT COUNT(*) FROM tech_host_gaps').fetchone()[0],1)

    def test_wal_writer_commits_after_cursor_read(self):
        # A real WAL commit invalidates the collector's snapshot just before
        # its first write. A competing collector can also advance the cursor.
        path = Path(self.tmp.name) / 'stats.db'
        self.assertEqual(self.db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        t = self.midnight
        insert = 'INSERT INTO tech_intervals(a,b,ok) VALUES(?,?,?)'
        interval = (t * tech.US, t * tech.US + 1000, 1)
        with closing(sqlite3.connect(path, timeout=0)) as writer:
            with writer:
                writer.execute(insert, interval)
            existing = tech._existing
            cursors = []

            def after_read(conn, metric):
                result = existing(conn, metric)
                if metric == 'mcp' and conn is self.db:
                    cursors.append(result[0] if result else 0)
                    if len(cursors) == 1:
                        with writer:
                            writer.execute(insert, interval)
                            tech._roll_calls(writer, t + 60)
                        with writer:
                            writer.execute(insert, interval)
                return result

            with patch.object(tech, '_existing', side_effect=after_read):
                self.assertEqual(tech.collect(self.db, cost_path=self.costs, now=t+60), {})
            self.assertEqual(cursors, [0, 2])
            for _ in range(2):
                self.assertEqual(tech.collect(self.db, cost_path=self.costs, now=t+60), {})
                self.assertEqual(existing(self.db, 'mcp')[0], 3)
                result = self.summary(t, t+60)
                self.assertEqual((result['MCP 工具调用'], result['峰值 QPS'], result['最大并发调用']), (3, 3, 3))

    def test_persistent_wal_conflict_is_bounded_and_isolated(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        timeout = self.db.execute('PRAGMA busy_timeout').fetchone()
        path = Path(self.tmp.name) / 'stats.db'
        t = self.midnight
        existing = tech._existing
        with closing(sqlite3.connect(path, timeout=0)) as writer:
            def invalidate_snapshot(conn, metric):
                result = existing(conn, metric)
                if metric == 'mcp':
                    with writer:
                        writer.execute('INSERT INTO tech_intervals(a,b,ok) VALUES(?,?,1)',
                                       (t * tech.US, t * tech.US + 1000))
                return result

            with patch.object(tech, '_existing', side_effect=invalidate_snapshot):
                self.assertEqual(tech.collect(self.db, cost_path=self.costs, now=t+60),
                                 {'mcp': 'OperationalError'})
        self.assertEqual(self.db.execute('PRAGMA busy_timeout').fetchone(), timeout)
        self.assertFalse(self.db.in_transaction)
        self.assertIsNotNone(existing(self.db, 'host'))
        self.assertIsNone(existing(self.db, 'mcp'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM tech_latency').fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM tech_intervals').fetchone()[0], 3)
        self.assertEqual(tech.collect(self.db, cost_path=self.costs, now=t+60), {})
        self.assertEqual(self.summary(t, t+60)['MCP 工具调用'], 3)

    def test_rollback_replays_batches(self):
        self.db.commit()
        self.db.execute('INSERT INTO tech_intervals(a,b,ok) VALUES(1000,1100,1)')
        self.db.commit()
        self.db.execute('BEGIN')
        tech.collect(self.db, cost_path=self.costs, now=100)
        self.db.rollback()
        self.assertIsNone(tech.wait_peak(self.db,0,60))
        tech.collect(self.db, cost_path=self.costs, now=100)
        self.assertEqual(self.summary(0,60)['MCP 工具调用'],1)


class IngressTests(unittest.IsolatedAsyncioTestCase):
    def main_response(self, payload, headers):
        import server

        raw = json.dumps(payload).encode()
        handler = object.__new__(server.CedarToyHandler)
        handler.record_tool_statistics = True
        handler.command = 'POST'
        handler.path = '/mcp'
        handler.headers = httpx.Headers(headers)
        handler.headers['Content-Length'] = str(len(raw))
        handler.client_address = ('127.0.0.1',100)
        handler.rfile, handler.wfile = io.BytesIO(raw), io.BytesIO()
        handler._start_mcp_diagnostic = Mock()
        handler._request_rate_limit_identity = Mock(return_value='test')
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        with patch.object(server,'DUEL_GATEWAY_SHARED_SECRET','test-secret'), \
             patch.object(server,'_check_request_rate_limit',return_value=True), \
             patch.object(server,'_handle_root_mcp',return_value={'id':1,'result':{'isError':True}}):
            handler.do_POST()
        return httpx.Response(200, content=handler.wfile.getvalue(), headers=dict(c.args for c in handler.send_header.call_args_list))

    async def test_outer_calls_and_final_success_only_once(self):
        api = {'id':1,'method':'tools/call','params':{'name':'guide'}}
        intervals, backend = [], []
        async def upstream(request):
            path = request.url.path
            if path == '/mcp':
                return self.main_response(json.loads(request.content), dict(request.headers))
            if path.endswith('/prepare'):
                return httpx.Response(200,json={'kind':'ready','ticket':'t','backend_payload':
                    {'action':'state','room_id':'R','player_id':'P','wait':True}})
            if path.endswith('/finalize'):
                return httpx.Response(200,json={'ok':True,'body':{'id':1,'result':{'content':[]}}})
            if path.endswith('/mcp/play'):
                backend.append(path)
                return httpx.Response(200,json={'ok':True,'status':'still_waiting' if len(backend)==1 else 'playing'})
            self.fail('Unexpected internal route')
        with patch.object(tech,'submit',side_effect=intervals.append):
            self.main_response(api, {})
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                app = edge.create_app(http_client=client,shared_secret='test-secret',statistics=True)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as outer:
                    proxied = await outer.post('/mcp',json=api)
                    self.assertNotIn(tech.OUTCOME,proxied.headers)
                    self.assertTrue(proxied.json()['result']['isError'])
                    await outer.post('/mcp',json={**api,'method':'tools/list'})
                    await outer.post('/mcp',json={'id':2,'method':'tools/call','params':{'name':'play',
                        'arguments':{'game':'duel','action':'state','params':{'wait':True}}}})
        self.assertEqual([i[-1] for i in intervals],[0,0,1])
        self.assertTrue(all(i[2] is None for i in intervals[:2]))
        self.assertLessEqual(intervals[2][2],intervals[2][3])
        self.assertEqual(len(backend),2)

    async def test_preview_does_not_measure_gateway_or_main(self):
        async def upstream(request):
            return self.main_response(json.loads(request.content), dict(request.headers))
        with patch.object(tech, 'submit') as submit:
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                app = edge.create_app(http_client=client, shared_secret='test-secret', statistics=True)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as outer:
                    for name in ('get_guide', 'play'):
                        call = {'id':1, 'method':'tools/call', 'params':{'name':name, 'arguments':{'game':'kline_tea'}}}
                        self.main_response(call, {})
                        response = await outer.post('/mcp', json=call)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
            submit.assert_not_called()

    async def test_switch_retry_and_exhaustion(self):
        costs = import_module('turtle-soup.backend.api_costs')
        @costs.count_pool_switches
        async def call(nodes, success):
            for node in nodes:
                costs.record({'id':node},'judge',0)
            if not success:
                raise ValueError('test failure')
            return 'valid'
        with patch.object(costs,'_enqueue') as queued:
            await call([1],True)
            await call([1,1],True)
            await call([1,2,3],True)
            with self.assertRaises(ValueError):
                await call([2,3],False)
        self.assertEqual([c.args[0]['recovered'] for c in queued.call_args_list if c.args[0].get('type')=='switch'],[1,0])

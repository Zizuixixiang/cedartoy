"""Five mounted assessments, real HTTP handlers, signed identities and temporary SQLite."""

import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from tests_toy.tarot_server_test_bootstrap import install_missing_optional_game_stubs

install_missing_optional_game_stubs()
import server
from cedar_backend import personality_tests as tests


class PersonalityIntegrationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for name, value in [
            ('SESSIONS_DB_PATH', self.folder / 'sessions.db'),
            ('TURTLE_DB_PATH', self.folder / 'accounts.db'),
            ('VENDOR_SAVE_ROOT', self.folder / 'saves'),
            ('TOY_SECRET', 'fixture-secret'),
        ]:
            stack.enter_context(patch.object(server, name, value))
        with server._db_connect() as conn:
            conn.executescript("""
                CREATE TABLE toy_users(id INTEGER PRIMARY KEY, username TEXT, is_ai INTEGER, deleted_at TEXT,
                    last_active_at TEXT, ai_token_version INTEGER DEFAULT 0);
                CREATE TABLE user_bindings(human_user_id INTEGER,ai_user_id INTEGER);
                INSERT INTO toy_users(id,username,is_ai) VALUES (1,'Reader',0),(2,'Machine',1),(3,'Another',0);
                INSERT INTO user_bindings VALUES(1,2);
                CREATE TABLE ai_access_tokens(token_hash TEXT PRIMARY KEY,user_id INTEGER,generation INTEGER,
                    format_version INTEGER,revoked_at_epoch INTEGER);
            """)
            self.ai = server._issue_ai_token_in_transaction(conn, {'id': 2, 'is_ai': True})
        self.human = server._jwt_encode(dict(user_id=1, is_ai=False))
        self.other = server._jwt_encode(dict(user_id=3, is_ai=False))
        # Unrelated satellites, legacy migration, announcements and throttling must not run in a fixture.
        for name in (
            '_auto_migrate_legacy_account_saves',
            '_anti_addiction_context',
            '_anti_addiction_preflight',
        ):
            stack.enter_context(patch.object(server, name, return_value=None))
        for name in (
            '_duel_unread_request_reminder',
            '_mcp_forced_announcement',
            '_feedback_unread_reminder',
        ):
            stack.enter_context(patch.object(server, name, return_value=''))
        stack.enter_context(patch.object(server, '_check_request_rate_limit', return_value=True))
        stack.enter_context(
            patch.object(server, '_finalize_play_response', side_effect=lambda value, **kwargs: value)
        )

    def request(self, path, body=None, bearer=''):
        h = object.__new__(server.CedarToyHandler)
        h.path, h.client_address = path, ('127.0.0.1', 12345)
        raw = json.dumps(body).encode() if body is not None else b''
        h.headers = {'Content-Length': str(len(raw))}
        if bearer:
            h.headers['Authorization'] = 'Bearer ' + bearer
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.send_header, h.end_headers, h.send_response = Mock(), Mock(), Mock()
        h.do_GET() if body is None else h.do_POST()
        return h.send_response.call_args.args[0], h.wfile.getvalue().decode()

    def mcp(self, game, action, params, *, path_token=False, token=None, error=False):
        token = self.ai if token is None else token
        status, raw = self.request(
            '/' + token if path_token else '/mcp',
            dict(
                jsonrpc='2.0',
                id=1,
                method='tools/call',
                params=dict(
                    name='play',
                    arguments=dict(
                        game=game,
                        action=action,
                        player_id='1',
                        params={'slot': 2, 'player_id': '1', **params},
                    ),
                ),
            ),
            '' if path_token else token,
        )
        self.assertEqual(status, 200)
        r = json.loads(raw)['result']
        self.assertEqual(bool(r.get('isError')), error, r)
        message = r['content'][0]['text']
        return message if error else json.loads(message)

    def web(self, game, action, params, *, token=None, status=200):
        code, raw = self.request(
            '/api/' + game + '/' + action,
            {'player_id': 'guest:webfixture', **params},
            self.human if token is None else token,
        )
        self.assertEqual(code, status, raw[:500])
        return json.loads(raw)

    @staticmethod
    def meta(state):
        return dict(session_id=state['session_id'], expected_revision=state['answer_revision'])

    def finish(self, game, call, mode, restart=None):
        params = dict(mode=mode)
        if restart:
            params.update(session_id=restart['session_id'], restart=True, confirm=True)
        state = call(game, 'start', params)
        while not state['complete']:
            web = 'saved_answers' in state
            visible = state['questions'][state['progress'] :] if web else state['questions']
            options = [q.get('options') or state['options'] for q in visible]
            values = [opts[len(opts) // 2]['value'] for opts in options]
            if mode == 'full':
                action, args = 'answer', dict(answer=values[0])
            else:
                action, args = 'answer_batch', dict(answers=values)
            args.update(self.meta(state))
            state = call(game, action, args)
        self.assertEqual(call(game, action, args), state)
        return state

    def test_lbti_shared_pair_analysis_web_and_mcp(self):
        from open_personality_tests import lbti
        from tests_toy.test_open_personality_tests import lbti_answers

        for call, code in ((self.web, 'WHITEMOON'), (self.mcp, 'DAZI')):
            run = call('lbti', 'start', {'mode': 'full_fast'})
            call('lbti', 'answer_batch', {**self.meta(run), 'answers': lbti_answers(lbti.TYPES[code]['pattern'])})
        own = self.web('lbti', 'share', {})
        peer = self.mcp('lbti', 'share', {})
        web = self.web('lbti', 'compare', {'player_id_b': peer['pair_code']})
        mcp = self.mcp('lbti', 'compare', {'player_id_b': own['pair_code']})
        view = web['result_data']
        self.assertEqual(view['pair'], dict(a='WHITEMOON', b='DAZI', a_to_b='原表未列出', b_to_a='原表未列出'))
        info = view['analysis']
        self.assertIn('熟悉的约会', info['fit'])
        self.assertIn('你习惯在争执后等对方先开口', info['friction'])
        self.assertIn('对方习惯在争执后等对方先开口', mcp['result'])
        self.assertIn('几点回来谈', info['advice'])
        self.assertIn(info['friction'], web['result'])
        self.assertEqual(view['description'], '白月光型与搭子恋人')
        self.assertTrue(mcp['result'].startswith('搭子恋人与白月光型\n十维原分（2～8，我/对方）\n'))
        for row in info['dimensions']:
            self.assertEqual(set(row), {'name', 'a', 'b'})
            self.assertIn(f"{row['name']} {row['a']}/{row['b']}", web['result'])
            self.assertIn(f"{row['name']} {row['b']}/{row['a']}", mcp['result'])
        for key in ('basis', 'fit', 'advice'):
            self.assertIn(info[key], mcp['result'])
        self.assertEqual(set(info), {'dimensions', 'basis', 'fit', 'friction', 'advice'})
        self.assertEqual(set(mcp), {'ok', 'comparison', 'complete', 'game', 'result', 'slot'})
        for secret in (own['pair_code'], peer['pair_code'], '2:2', 'Reader', 'Machine',
                       'receipt', 'answers', 'scores', 'rankings', 'session_id'):
            self.assertNotIn(secret, json.dumps([web, mcp], ensure_ascii=False))
        with sqlite3.connect(server.SESSIONS_DB_PATH) as db:
            db.execute("UPDATE test_results SET result_detail=json_remove(result_detail, '$.levels', '$.scores') "
                       "WHERE game='lbti' AND player_id='2:2'")
        legacy = self.web('lbti', 'compare', {'player_id_b': peer['pair_code']})['result_data']
        self.assertEqual(legacy['pair'], view['pair'])
        self.assertEqual(legacy['analysis']['dimensions'], [{**row, 'b': None} for row in info['dimensions']])
        self.assertIn('对方 · 类型原型', legacy['analysis']['basis'])
        self.assertIn('你 · 类型原型', self.mcp('lbti', 'compare', {'player_id_b': own['pair_code']})['result'])
        self.web('lbti', 'unshare', {})
        self.mcp('lbti', 'compare', {'player_id_b': own['pair_code']}, error=True)

    def test_twelve_affection_source_credit(self):
        guide = json.loads(server._tool_get_guide({'game': 'twelve_affection'}))['guide']
        source_doc = (Path(__file__).resolve().parents[1] / 'twelve_affection' / 'README.md').read_text()
        credit = (
            '人格分类灵感来源于 @宿醉羊的《十二系情感人设》，题库参考 LAS 爱情态度理论，'
            '计分规则、人格解读及配对分析由 CedarToy 独立设计。'
        )
        for text in (guide, source_doc):
            self.assertEqual(text.count(credit), 1)
            self.assertIn('https://4mexrkuzd1fqu.doubao.link/app/app_17hjyrxb10q', text)
            self.assertIn('https://doi.org/10.1037/0022-3514.50.2.392', text)
        state = self.mcp('twelve_affection', 'start', {'mode': 'full'})
        self.assertNotIn('@宿醉羊', json.dumps(state, ensure_ascii=False))
        self.assertIn('非专业心理量表', state['instructions'])

    def test_five_web_and_mcp_full_batch_restore_retest(self):
        for game in tests.TITLES:
            with self.subTest(game=game):
                status, page = self.request('/' + game)
                self.assertEqual(status, 200)
                self.assertIn(tests.TITLES[game], page)
                self.assertIn('"personality": true', page)
                state = self.finish(game, self.web, 'full')
                self.assertEqual(state['player_id'], '1')
                self.web(game, 'start', dict(restart=True, session_id=state['session_id']), status=400)
                state2 = self.finish(game, self.web, 'full_fast', state)
                self.assertEqual(state['result_data'], state2['result_data'])
                self.assertEqual(self.web(game, 'result', {})['result_data'], state2['result_data'])
                report = self.finish(game, lambda *a: self.mcp(*a, path_token=True), 'full')
                self.assertEqual(report['player_id'], '2:2')
                fast = self.finish(game, self.mcp, 'full_fast', report)
                self.assertEqual(self.mcp(game, 'get_result', {})['result'], fast['result'])
                self.assertEqual(
                    self.mcp(game, 'share', {})['summary'],
                    tests.TITLES[game] + ' · ' + self.mcp(game, 'status', {})['summary'],
                )
                self.mcp(game, 'result', {'slot': 3}, error=True)
                self.web(game, 'result', {}, token=self.ai, status=403)
                self.mcp(game, 'status', {}, token=self.human, error=True)

    def test_compare_authorization_exact_result_owner_and_slot(self):
        for game in tests.TITLES:
            with self.subTest(game=game):
                human = self.finish(game, self.web, 'full_fast')
                self.finish(game, self.mcp, 'full_fast')
                if game == 'ipip_big_five':
                    self.assertNotIn('pair_code', self.web(game, 'share', {}))
                    self.web(game, 'compare', {'player_id_b': '2:2'}, status=400)
                    continue
                self.web(game, 'compare', {'player_id_b': '2:2'}, status=404)
                code = self.mcp(game, 'share', {})['pair_code']
                pair = self.web(game, 'compare', {'player_id_b': '2:2', 'player_id_a': '3'})
                by_code = self.web(game, 'compare', {'player_id_b': code})
                self.assertEqual(pair, by_code)
                serialized = json.dumps(pair, ensure_ascii=False)
                for private in (
                    'evidence',
                    'saved_answers',
                    'receipt',
                    'session_id',
                    'retreat_count',
                    'pair_code',
                    code,
                ):
                    self.assertNotIn(private, serialized)
                for invalid in ('2', '2:3', '2:12', '1:2', 'Machine:0', 'guest:webother'):
                    self.web(game, 'compare', {'player_id_b': invalid}, status=404)
                self.finish(game, lambda *args: self.web(*args, token=self.other), 'full_fast')
                self.web(game, 'compare', {'player_id_b': 'Machine:2'}, token=self.other, status=404)
                self.web(game, 'share', {'session_id': human['session_id']})
                self.mcp(game, 'compare', {'player_id_b': 'Reader'})
                self.mcp(game, 'unshare', {})
                self.web(game, 'compare', {'player_id_b': code}, status=404)
                code = self.mcp(game, 'share', {})['pair_code']
                with server._db_connect() as conn:
                    conn.execute("UPDATE toy_users SET deleted_at='gone' WHERE id=2")
                self.web(game, 'compare', {'player_id_b': code}, status=404)
                with server._db_connect() as conn:
                    conn.execute('UPDATE toy_users SET deleted_at=NULL WHERE id=2')

    def test_private_code_lifecycle_and_legacy_grants(self):
        game = 'kuma'
        completed = self.finish(game, self.web, 'full_fast')
        code = completed['pair_code']
        sid = {'session_id': completed['session_id']}
        self.assertFalse(completed['shared'])
        status, body = self.request('/api/kuma/result?player_id=2', bearer=self.human)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['pair_code'], code)
        with sqlite3.connect(server.SESSIONS_DB_PATH) as db:
            saved = json.loads(db.execute("SELECT result_detail FROM test_results WHERE player_id='1'").fetchone()[0])
        self.assertNotIn('share_owner', saved)  # Also denied by the pre-change ID lookup.
        self.assertNotIn(code, json.dumps(completed['result_data']))
        self.finish(game, self.mcp, 'full_fast')
        self.mcp(game, 'compare', {'player_id_b': 'Reader'}, error=True)
        pair = self.mcp(game, 'compare', {'player_id_b': code})
        self.assertNotIn(code, json.dumps(pair))
        self.assertEqual(self.web(game, 'result', {'player_id': '2:2'})['pair_code'], code)
        self.web(game, 'result', {'player_id': '1'}, token=self.other, status=404)
        self.web(game, 'result', {'player_id': '1'}, token='', status=400)
        self.web(game, 'result', {}, token='', status=404)

        # Explicit shares use the original persisted representation and keep the existing code.
        self.web(game, 'share', {**sid, 'code_only': 'true'}, status=400)
        self.mcp(game, 'compare', {'player_id_b': 'Reader'}, error=True)
        self.assertEqual(self.web(game, 'share', sid)['pair_code'], code)
        self.assertEqual(self.mcp(game, 'compare', {'player_id_b': 'Reader'}), pair)
        self.assertTrue(self.web(game, 'status', {})['shared'])
        self.web(game, 'share', {**sid, 'code_only': True})
        self.mcp(game, 'compare', {'player_id_b': '1'}, error=True)
        self.assertEqual(self.mcp(game, 'compare', {'player_id_b': code}), pair)

        self.web(game, 'unshare', sid)
        # Unshared legacy rows and earlier revocations are indistinguishable.
        for action in ('status', 'result', 'start', 'get_result'):
            self.assertNotIn('pair_code', self.web(game, action, {}))
        status, body = self.request('/api/kuma/status', bearer=self.human)
        self.assertEqual(status, 200)
        self.assertNotIn('pair_code', json.loads(body))
        self.mcp(game, 'compare', {'player_id_b': code}, error=True)
        new_code = self.web(game, 'share', {**sid, 'code_only': True})['pair_code']
        self.assertNotEqual(code, new_code)
        self.mcp(game, 'compare', {'player_id_b': 'Reader'}, error=True)
        self.web(game, 'start', {**sid, 'mode': 'full_fast', 'restart': True, 'confirm': True})
        self.mcp(game, 'compare', {'player_id_b': new_code}, error=True)
        self.web(game, 'share', sid, status=400)

    def test_rekeyed_save_does_not_transfer_grants(self):
        game = 'kuma'
        guest = self.finish(game, lambda *args: self.web(*args, token=''), 'full_fast')
        code = self.web(game, 'share', {}, token='')['pair_code']
        # Claims and slot moves change the storage key without rewriting the grant owner.
        with sqlite3.connect(server.SESSIONS_DB_PATH) as db:
            db.execute('UPDATE test_results SET player_id=? WHERE game=? AND player_id=?',
                       ('1', game, guest['player_id']))
        restored = self.web(game, 'result', {})
        self.assertFalse(restored['shared'])
        self.assertNotIn(code, json.dumps(restored))
        self.web(game, 'compare', {'player_id_b': code}, status=404)
        self.finish(game, self.mcp, 'full_fast')
        self.mcp(game, 'compare', {'player_id_b': 'Reader'}, error=True)
        replacement = self.web(game, 'share', {'code_only': True})['pair_code']
        self.assertNotEqual(code, replacement)
        self.mcp(game, 'compare', {'player_id_b': replacement})
        self.mcp(game, 'compare', {'player_id_b': 'Reader'}, error=True)

    def test_fwti_branch_revisions_and_retries(self):
        for mode in ('full', 'full_fast'):
            state = self.web('fwti', 'start', dict(mode=mode), token='' if mode == 'full' else self.human)

            def call(action, params, status=200):
                return self.web(
                    'fwti', action, params, token='' if mode == 'full' else self.human, status=status
                )

            self.assertEqual([q['id'] for q in state['questions']], [0])
            call('answer_batch', {**self.meta(state), 'answers': [1] * 33}, 400)
            for status in (0, 1, 2, 3):
                args = {**self.meta(state), 'answer': status, 'question_id': 0}
                state = call('answer', args)
                self.assertEqual(state, call('answer', args))
                self.assertEqual(len(state['questions']), 33)
                self.assertEqual(state['saved_answers'], [status])
                self.assertEqual(state['questions'][-1]['id'], 37 if status == 3 else 32)
                if mode == 'full':
                    state = call('answer', {**self.meta(state), 'answer': 0})
            call('answer', {**args, 'answer': 2}, 400)
            self.assertEqual(state['saved_answers'], call('result', {})['saved_answers'])

    def test_five_mcp_answer_revision_and_retry(self):
        for game in tests.TITLES:
            with self.subTest(game=game):
                state = self.mcp(game, 'start', {})
                params = state['answer_params_example']
                self.assertEqual(params['answer_revision'], 0)
                next_state = self.mcp(game, 'answer', params)
                self.assertEqual((next_state['progress'], next_state['answer_revision']), (1, 1))
                retry = {**self.meta(state), 'answer': params['answer']}
                self.assertEqual(self.mcp(game, 'answer', {'command': json.dumps(retry)}), next_state)

    def test_fwti_mcp_revision_validation(self):
        state = self.mcp('fwti', 'start', {'mode': 'full_fast'})
        base = {'session_id': state['session_id'], 'answer': 0}

        def reject(params, message):
            error = self.mcp('fwti', 'answer', {**base, **params}, error=True)
            self.assertIn(message, error)

        reject({}, '缺少答案版本')
        for key in ('answer_revision', 'expected_revision'):
            for value in (False, 0.0, '0', None):
                with self.subTest(key=key, value=value):
                    reject({key: value}, '整数')
            for outer, inner in ((False, 0), (0, 0.0), (1, 0)):
                reject({key: outer, 'command': json.dumps({key: inner})}, '冲突')
        reject({'answer_revision': 1, 'expected_revision': 0}, '冲突')
        reject({'answer_revision': 0, 'command': '{"expected_revision":1}'}, '冲突')
        reject({'command': '{"answer_revision":1,"expected_revision":0}'}, '冲突')
        reject({'answer_revision': 0, 'session_id': 'other'}, '测试已更换')
        self.assertEqual(self.mcp('fwti', 'status', {})['answer_revision'], 0)

        params = {**base, 'answer_revision': 0}
        current = self.mcp('fwti', 'answer', {'command': json.dumps(params)})
        self.assertEqual((current['progress'], current['answer_revision']), (1, 1))
        self.assertEqual(self.mcp('fwti', 'answer', {**params, 'expected_revision': 0}), current)
        self.assertEqual(self.mcp('fwti', 'answer', {**params, 'command': json.dumps(params)}), current)
        reject({'expected_revision': 0, 'answer': 1}, '答案版本已变化')
        reject({'answer_revision': 0, 'expected_revision': 1}, '冲突')
        reject({'answer_revision': False, 'expected_revision': 0}, '整数')
        other = self.mcp('fwti', 'start', {'slot': 3})
        reject({'slot': 3, 'answer_revision': 0}, '测试已更换')
        self.assertEqual(self.mcp('fwti', 'status', {'slot': 3}), other)

        restart = {'restart': True, 'confirm': True, 'session_id': state['session_id']}
        self.mcp('fwti', 'start', {**restart, 'answer_revision': 0}, error=True)
        self.assertEqual(self.mcp('fwti', 'status', {}), current)

    def test_strict_client_command_and_saved_versions(self):
        state = self.mcp('kuma', 'start', {'command': '{"mode":"full_fast"}'})
        args = {**self.meta(state), 'answers': [-2] * 20}
        self.mcp('kuma', 'answer_batch', {'command': json.dumps({**args, 'player_id': '1'})}, error=True)
        completed = self.mcp('kuma', 'answer_batch', {'command': json.dumps(args)})
        self.assertTrue(completed['complete'])
        alias = {**args, 'answer_revision': args['expected_revision']}
        del alias['expected_revision']
        self.assertEqual(completed, self.mcp('kuma', 'answer_batch', alias))
        self.assertEqual(completed, self.mcp('kuma', 'answer_batch', {'command': json.dumps(alias)}))
        self.mcp('kuma', 'answer_batch', {'session_id': args['session_id'], 'answers': args['answers']}, error=True)
        self.mcp('kuma', 'answer_batch', {'command': json.dumps({**args, 'answers': [0] * 20})}, error=True)
        self.assertEqual(self.mcp('kuma', 'get_result', {})['result'], completed['result'])

    def test_standalone_progress_and_report_restore(self):
        from open_personality_tests import build_engine

        args = {'player_id': 'guest:webfixture'}
        engine = build_engine('fwti', str(server.SESSIONS_DB_PATH))
        engine.start({**args, 'mode': 'full'})
        engine.answer({**args, 'answer': 3})
        state = self.web('fwti', 'status', {}, token='')
        self.assertEqual(state['saved_answers'], [3])
        self.assertEqual(
            self.web('fwti', 'answer', {**self.meta(state), 'answer': 0}, token='')['progress'], 2
        )
        engine = build_engine('kuma', str(server.SESSIONS_DB_PATH))
        engine.start({**args, 'mode': 'full_fast'})
        engine.answer_batch({**args, 'answers': [0] * 20})
        restored = self.web('kuma', 'result', {}, token='')
        self.assertIn('INFP', restored['result_data']['headline'])

    def test_guest_and_neutral_projections(self):
        own = self.finish('twelve_affection', lambda *args: self.web(*args, token=''), 'full_fast')
        self.assertIn('十二系同分', own['result_data']['headline'])
        shared = self.web('twelve_affection', 'share', {}, token='')
        self.assertNotIn('重力系', shared['summary'])
        self.assertNotIn('guest:', json.dumps(shared))
        self.assertIn('示例画像', json.dumps(own['result_data'], ensure_ascii=False))
        for fake in ('guest:webfixture', '2:2'):
            self.mcp('twelve_affection', 'status', {'player_id': fake}, token='', error=True)
        self.finish('twelve_affection', self.web, 'full_fast')
        pair = self.web('twelve_affection', 'compare', {'player_id_b': shared['pair_code']})
        self.assertNotIn('guest:webfixture', json.dumps(pair))
        self.assertIsNone(pair['result_data']['player_b']['primary'])
        sid = own['session_id']
        self.web('twelve_affection', 'start', dict(mode='full_fast', restart=True, confirm=True, session_id=sid), token='')
        self.web('twelve_affection', 'compare', {'player_id_b': shared['pair_code']}, status=404)
        self.finish('twelve_affection', lambda *args: self.web(*args, token=''), 'full_fast')
        self.web('twelve_affection', 'compare', {'player_id_b': shared['pair_code']}, status=404)
        self.web('twelve_affection', 'share', {'session_id': sid}, token='', status=400)


class ColdProcessTests(unittest.TestCase):
    def test_cold_process_progress_and_result(self):
        worker = """
import sys,json
from cedar_backend.personality_tests import execute,TITLES
step=sys.argv[1]
for game in TITLES:
    base={'player_id':'guest:regcheck'}
    state=execute(game,'start' if step=='start' else 'status',{**base,'mode':'full_fast'})
    if step=='start':
        assert not state['complete'] and state['progress']==0
    elif step=='finish':
        while not state['complete']:
            state=execute(game,'answer_batch',{**base,'session_id':state['session_id'],
                'expected_revision':state['answer_revision'],'answers':[(q.get('options') or state['options'])[0]['value'] for q in state['questions']]})
    else:
        assert state['complete'] and execute(game,'get_result',base)['result']
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SESSIONS_DB=tmp + '/s.db', TURTLE_SOUP_DB=tmp + '/a.db')
            for step in ('start', 'finish', 'read'):
                subprocess.run([sys.executable, '-B', '-c', worker, step], check=True, env=env, timeout=30)

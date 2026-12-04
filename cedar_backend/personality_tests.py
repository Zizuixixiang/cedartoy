"""Platform transport for the five personality tests. Only the caller resolves identity."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time

import game_activity
import open_personality_tests as opened
from open_personality_tests import fwti, ipip_big_five, kuma, lbti
from scale_test_engine import JsonRpcError, MAX_SESSIONS, PLAYER_ID_RE
from twelve_affection import handler as twelve, scoring as affection
from .question_volume import guide_volume

TITLES = {twelve.GAME: twelve._engine.title, **{g: opened.get_intro(g)['title'] for g in opened.GAMES}}
TITLES['ipip_big_five'] = 'IPIP 大五人格'
AUTHORS = {
    twelve.GAME: 'CedarToy',
    'lbti': 'YOU-k',
    'fwti': 'Innei',
    'kuma': 'Kuma Type Shindan',
    'ipip_big_five': 'IPIP',
}
ENGINES = {
    twelve.GAME: twelve._engine,
    **{
        g: opened.build_engine(g, lambda: os.getenv('SESSIONS_DB', '/opt/cedartoy/data/sessions.db'))
        for g in opened.GAMES
    },
}
SOURCES = {
    twelve.GAME: (
        '人格分类灵感来源于 @宿醉羊的《十二系情感人设》，题库参考 LAS 爱情态度理论，'
        '计分规则、人格解读及配对分析由 CedarToy 独立设计。 '
        'https://4mexrkuzd1fqu.doubao.link/app/app_17hjyrxb10q · https://doi.org/10.1037/0022-3514.50.2.392'
    )
}
for game in opened.GAMES:
    intro = opened.get_intro(game)
    SOURCES[game] = ' · '.join(intro[k] for k in ('author', 'url', 'license'))


def is_mcp_guest(player):
    return (
        isinstance(player, str)
        and player.startswith('guest:')
        and not player.startswith('guest:web')
        and PLAYER_ID_RE.fullmatch(player) is not None
    )


def human_configs():
    return {
        game: dict(
            handler=engine,
            player_id_re=PLAYER_ID_RE,
            title=TITLES[game],
            subtitle=game.replace('_', ' ').upper(),
            source=SOURCES[game],
            personality=True,
            compare=engine.supports_compare,
            total=33 if game == 'fwti' else len(engine.questions.get_questions('full')),
        )
        for game, engine in ENGINES.items()
    }


def guide(game):
    engine = ENGINES[game]
    example = {
        'session_id': '<session_id>',
        'answer_revision': 0,
        'answer': _path(engine, [])[0]['options'][0]['value'],
    }
    params = json.dumps(example, separators=(',', ':'))
    command = json.dumps({'command': params}, separators=(',', ':'))
    text = [
        TITLES[game],
        engine.prompt,
        SOURCES[game],
        guide_volume(game),
        f'play(game="{game}", action="start", params={{"mode":"full"}})。游客在外层传唯一英数字 player_id。'
        'start(mode="full"逐题或"full_fast"批量)，status 恢复。'
        'answer 和 answer_batch 均照填最近返回的 session_id、answer_revision（整数，旧名 expected_revision 也可）。'
        'answer 选当前题的选项值，answer_batch 用 answers 数组提交本批选项值。'
        f'\n逐题示例：play(game="{game}", action="answer", params={params})。'
        f'客户端若过滤动态字段或限制负数，同一调用改用 params={command}。\n'
        'get_result 取完整报告；share 分享摘要。重测用 start(mode, restart=true, confirm=true, session_id)。'
        '账号用 params.slot=1～5 选择存档槽。',
    ]
    if game == 'ipip_big_five':
        text.append('50 项未验证中译；五维各报 10～50 原分。')
    if game == 'fwti':
        text.append(
            '先答状态（快速模式先交一项），再答所选路径的32题。answer 可传 question_id 改答已答题；'
            '改状态会清空后续答案。隐藏人格和附加称号分别计，原版「母单纪念碑」在此题库不可达。'
        )
    if engine.supports_compare:
        text.append(
            'share 返回本成绩的对测码，可用 unshare 撤回。compare(player_id_b=对测码)；'
            '已分享的绑定账号也可用用户名或数字ID，指定小机槽用 id:槽号。'
        )
    return '\n'.join(text)


def _path(engine, answers):
    if engine.game == 'fwti':
        return fwti.question_path(answers[0] if answers else None)
    return engine.questions.get_questions('full')


def _active(engine, player, mode, run, web):
    answers = run['answers']
    path = _path(engine, answers)
    start = len(answers)
    fast = mode == 'full_fast'
    limit = engine.questions.fast_batch_size(mode) if fast else 1
    visible = path if web else path[start : start + limit]
    questions = [
        dict(engine._public_question(q), id=q['id'], number=n)
        for n, q in enumerate(visible, 1 if web else start + 1)
    ]
    state = dict(
        ok=True,
        game=engine.game,
        player_id=player,
        mode=mode,
        edition=mode,
        complete=False,
        total=len(path),
        progress=start,
        answer_revision=run['revision'],
        session_id=run['sid'],
        questions=questions,
    )
    if web:
        state['saved_answers'] = answers
    elif len(questions) > 1 and all(q['options'] == questions[0]['options'] for q in questions):
        state['options'] = questions[0]['options']
        for q in questions:
            del q['options']
    if not start:
        state['instructions'] = engine.prompt
        if not web and (not fast or engine.game == 'fwti'):
            state['answer_params_example'] = {
                'session_id': run['sid'],
                'answer_revision': run['revision'],
                'answer': questions[0]['options'][0]['value'],
            }
    return state


def _batch_retreats(path, final, changes):
    # The browser edits its fast answer card offline. Rewind actual selections using
    # original question IDs, checking each transition against this branch's choices.
    if not isinstance(changes, list) or not isinstance(final, list) or len(final) != len(path) - 1:
        raise JsonRpcError(-32602, '改答记录与当前分支不符。')
    choices = {q['id']: {o['value'] for o in q['options']} for q in path[1:]}
    last = {q['id']: v for q, v in zip(path[1:], final)}
    for change in reversed(changes):
        if not isinstance(change, list) or len(change) != 3 or any(type(x) is not int for x in change):
            raise JsonRpcError(-32602, '改答记录格式无效。')
        qid, before, after = change
        allowed = choices.get(qid, ())
        if before == after or before not in allowed or after not in allowed or last[qid] != after:
            raise JsonRpcError(-32602, '改答记录与所选答案不符。')
        last[qid] = before
    return len(changes)


def _update(engine, mode, run, action, args, web):
    answers = run['answers']
    path = _path(engine, answers)
    index = len(answers)
    if 'changes' in args:
        if not (web and engine.game == 'fwti' and mode == 'full_fast' and answers):
            raise JsonRpcError(-32602, '当前模式不接收批量改答记录。')
        switching = action == 'answer' and args.get('question_id') == 0 and args.get('answer') != answers[0]
        if not switching and action != 'answer_batch':
            raise JsonRpcError(-32602, '仅在提交答题卡或切换分支时结算改答。')
        final = args.get('branch_answers') if switching else args.get('answers')
        run['retreat_count'] += _batch_retreats(path, final, args['changes'])
    if action == 'answer':
        value = engine._coerce_answer(args.get('answer'))
        if 'question_id' in args:
            ids = [q['id'] for q in path]
            qid = args['question_id']
            if type(qid) is not type(ids[0]) or qid not in ids or ids.index(qid) > index:
                raise JsonRpcError(-32602, '请先完成前面的题目，或选择已答过的题目。')
            index = ids.index(qid)
        if mode != 'full' and not (engine.game == 'fwti' and (index == 0 or index < len(answers))):
            raise JsonRpcError(-32602, '快速模式请提交本批答案。')
        engine._validate_question_answer(path[index], value)
        if index == len(answers):
            answers.append(value)
        elif answers[index] != value:
            if engine.game == 'fwti' and index == 0:
                answers[:] = [value]
            else:
                answers[index] = value
                if engine.game == 'fwti':
                    run['retreat_count'] += 1
    else:
        count = len(path) - index
        if not web:
            count = min(count, engine.questions.fast_batch_size(mode))
        values = args.get('answers')
        if mode != 'full_fast' or not isinstance(values, list) or len(values) != count:
            raise JsonRpcError(-32602, f'快速模式本批需要 {count} 项答案。')
        values = [engine._coerce_answer(v) for v in values]
        for q, v in zip(path[index:], values):
            engine._validate_question_answer(q, v)
        answers.extend(values)
    path = _path(engine, answers)
    if len(answers) == len(path):
        if engine.game == 'fwti':
            return fwti.score(path, answers, run['retreat_count'])
        return engine.scoring.score_answers(path, answers)


def _receipt(action, args):
    keys = (
        'session_id',
        'expected_revision',
        'question_id',
        'answer',
        'answers',
        'changes',
        'branch_answers',
    )
    return hashlib.sha256(json.dumps([action, *[args.get(k) for k in keys]]).encode()).hexdigest()


def _command_params(args):
    # Strict clients expose only slot/command. Identity and routing stay outside this envelope.
    try:
        command = json.loads(args['command'])
    except (TypeError, ValueError):
        raise JsonRpcError(-32602, 'command 须为业务参数的 JSON 对象字符串。') from None
    fields = {
        'mode',
        'session_id',
        'expected_revision',
        'answer_revision',
        'restart',
        'confirm',
        'answer',
        'answers',
        'question_id',
        'player_id_b',
    }
    if not isinstance(command, dict) or command.keys() - fields:
        raise JsonRpcError(-32602, 'command 须为只含业务字段的 JSON 对象。')
    for key in command.keys() & args.keys():
        # Python equality treats false and 0 as equal, even inside answer arrays.
        if json.dumps(command[key], sort_keys=True) != json.dumps(args[key], sort_keys=True):
            raise JsonRpcError(-32602, f'command 与 params 的 {key} 冲突。')
    return {**args, **command}


def execute(game, action, args, *, web=False, account=None, account_connect=None, db_path=None):
    engine = ENGINES[game]
    player = engine._require_player_id(args, 'player_id')
    if not web and 'command' in args:
        args = _command_params(args)
    for key in ('answer_revision', 'expected_revision'):
        if key in args and type(args[key]) is not int:
            raise JsonRpcError(-32602, f'{key} 须为整数。')
    if 'answer_revision' in args:
        args = args.copy()
        revision = args.pop('answer_revision')
        if 'expected_revision' in args and args['expected_revision'] != revision:
            raise JsonRpcError(-32602, 'answer_revision 与 expected_revision 冲突。')
        args['expected_revision'] = revision
    now = time.time()
    with sqlite3.connect(db_path, isolation_level=None) if db_path else engine._connect() as conn:
        engine._init_db(conn)
        conn.execute('BEGIN IMMEDIATE')
        engine._cleanup_expired(conn, now)
        row = conn.execute(
            'SELECT mode, answers, created_at FROM test_sessions WHERE player_id=? AND game=?', (player, game)
        ).fetchone()
        stored = conn.execute(
            'SELECT result_value,result_detail,completed_at FROM test_results WHERE player_id=? AND game=?',
            (player, game),
        ).fetchone()
        detail = json.loads(stored[1]) if stored else {}
        mode, run = (row[0], json.loads(row[1])) if row else (detail.get('mode'), None)
        # The standalone packages also used these tables. Restore their fixed lists or FWTI
        # branch records lazily, without changing the stored score or losing pending answers.
        if row and (isinstance(run, list) or 'sid' not in run):
            prior = {'answers': run} if isinstance(run, list) else run
            run = {'sid': str(row[2]), 'revision': len(prior['answers']), 'retreat_count': 0, **prior}
        if stored and 'session_id' not in detail:
            detail.update(session_id=str(stored[2]), result_value=stored[0])
            if game == twelve.GAME:
                detail.update(affection._read_profile(stored[0], detail))
        sid = run['sid'] if run else detail.get('session_id')
        restart = args.get('restart') is True
        if action == 'start' and (restart or not sid):
            if sid and (args.get('confirm') is not True or args.get('session_id') != sid):
                raise JsonRpcError(-32602, '重测须确认并提供当前 session_id。')
            if run and 'expected_revision' in args and args['expected_revision'] != run['revision']:
                raise JsonRpcError(-32602, '进度已变化，请刷新后重试。')
            mode = args.get('mode', 'full')
            if mode not in engine.questions.VALID_MODES:
                raise JsonRpcError(-32602, 'mode 须为 full 或 full_fast。')
            if not row and conn.execute('SELECT COUNT(*) FROM test_sessions').fetchone()[0] >= MAX_SESSIONS:
                raise JsonRpcError(-32000, '当前测试人数过多，请稍后再试。')
            # A confirmed new run supersedes the public grant immediately, even if left unfinished.
            if 'pair_code' in detail:
                for key in ('share_owner', 'code_owner', 'share_role', 'pair_code'):
                    detail.pop(key, None)
                conn.execute(
                    'UPDATE test_results SET result_detail=? WHERE player_id=? AND game=?',
                    (json.dumps(detail, ensure_ascii=False), player, game),
                )
            run = dict(sid=secrets.token_hex(16), revision=0, answers=[], retreat_count=0)
            conn.execute(
                '''INSERT INTO test_sessions(player_id,game,mode,current_question,answers,created_at,last_active)
                VALUES(?,?,?,0,?,?,?) ON CONFLICT(player_id,game) DO UPDATE SET mode=excluded.mode,
                current_question=0, answers=excluded.answers, created_at=excluded.created_at,last_active=excluded.last_active''',
                (player, game, mode, json.dumps(run), now, now),
            )
            game_activity.observe_change(None, run['sid'])
        elif not sid:
            raise JsonRpcError(-32003, '还没有本测评的记录，请先开始作答。')
        elif action in ('answer', 'answer_batch'):
            if args.get('session_id') != sid:
                raise JsonRpcError(-32602, '测试已更换，请刷新后重试。')
            if 'expected_revision' not in args:
                raise JsonRpcError(-32602, '缺少答案版本，请带回 answer_revision。')
            receipt = _receipt(action, args)
            if receipt != (run.get('receipt') if run else detail.get('receipt')):
                rev = args['expected_revision']
                if not run or rev != run['revision']:
                    raise JsonRpcError(-32602, '答案版本已变化，请先恢复进度。')
                before = run['answers'].copy()
                result = _update(engine, mode, run, action, args, web)
                if before == run['answers']:
                    return _active(engine, player, mode, run, web)
                run.update(receipt=receipt, revision=rev + 1)
                game_activity.observe_change(rev, rev + 1)
                if result:
                    detail = dict(result, mode=mode, session_id=sid, receipt=receipt)
                    if web and engine.supports_compare:
                        _grant_code(detail, player, _share_role(account), code_only=True)
                    conn.execute(
                        '''INSERT INTO test_results(player_id,game,result_value,result_detail,completed_at)
                        VALUES(?,?,?,?,?) ON CONFLICT(player_id,game) DO UPDATE SET result_value=excluded.result_value,
                        result_detail=excluded.result_detail,completed_at=excluded.completed_at''',
                        (player, game, result['result_value'], json.dumps(detail, ensure_ascii=False), now),
                    )
                    conn.execute('DELETE FROM test_sessions WHERE player_id=? AND game=?', (player, game))
                    run = None
                else:
                    conn.execute(
                        'UPDATE test_sessions SET answers=?,current_question=?,last_active=? WHERE player_id=? AND game=?',
                        (json.dumps(run), len(run['answers']), now, player, game),
                    )
        elif action in ('share', 'unshare', 'compare'):
            if run or not stored:
                raise JsonRpcError(-32602, '请先完成本次作答。')
            if 'session_id' in args and args['session_id'] != sid:
                raise JsonRpcError(-32602, '结果已更新，请刷新后重试。')
            if web and action == 'share' and 'code_only' in args and type(args['code_only']) is not bool:
                raise JsonRpcError(-32602, 'code_only 须为布尔值。')
            response = _sharing(conn, engine, action, player, detail, args, account, account_connect,
                                code_only=web and args.get('code_only') is True)
            if web and action == 'compare' and game in ('lbti', 'fwti', 'kuma'):
                types, field = {'lbti': (lbti.TYPES, 'cn'), 'fwti': (fwti.TYPES, 'name'),
                                'kuma': (kuma.TYPES, 'name')}[game]
                for side in ('player_a', 'player_b'):
                    person = response['result_data'][side]
                    person['name'] = types[person['code']][field]
            return response
        elif action not in ('status', 'result', 'get_result', 'start'):
            raise JsonRpcError(-32602, '未知测评操作。')
        if run:
            return _active(engine, player, mode, run, web)
        owns_code = _owns_code(detail, player, _share_role(account))
        state = dict(
            ok=True,
            complete=True,
            game=game,
            player_id=player,
            session_id=detail['session_id'],
            mode=mode,
            shared=owns_code and detail.get('share_owner') == player,
        )
        if not web and action == 'status':
            return {**state, 'summary': summary(game, detail)}
        if web:
            from .personality_reports import report_view

            if engine.supports_compare and owns_code:
                state['pair_code'] = detail['pair_code']
            state['result_data'] = report_view(game, detail)
        else:
            state['result'] = engine.scoring.format_result(mode, detail)
        return state


def summary(game, d):
    code = d['result_value']
    if game == twelve.GAME:
        top = d['rank_groups'][0]
        if len(top) == 12:
            return '十二系同分 · 本次答卷没有分出主次'
        if len(top) > 1:
            return '首位并列 · ' + '、'.join(top)
        if d['low_separation']:
            return '前列接近 · ' + '、'.join(
                n for n in d['ranking'] if d['scores'][top[0]] - d['scores'][n] <= affection.LOW_GAP
            )
        return f"主人格 {top[0]} · 辅人格 {'、'.join(d['secondary'])}"
    if game == 'ipip_big_five':
        return ' · '.join(f'{name} {d["scores"][k]}/50' for k, (name, _) in ipip_big_five.DIMENSIONS.items())
    if game == 'lbti':
        return f'{lbti.TYPES[code]["cn"]}（{code}）'
    return f'{(fwti if game == "fwti" else kuma).TYPES[code]["name"]}（{code}）'


def _share_role(account):
    return 'guest' if not account else 'ai' if account.get('is_ai') else 'human'


def _owns_code(detail, player, role):
    owner = detail.get('share_owner') or detail.get('code_owner')
    return bool(detail.get('pair_code') and owner == player and detail.get('share_role') == role)


def _grant_code(detail, player, role, *, code_only):
    if not _owns_code(detail, player, role):
        detail.update(share_role=role, pair_code='pair-' + secrets.token_urlsafe(18))
    # share_owner is the existing explicit ID grant. Even older readers must deny private codes by ID.
    if code_only:
        detail.pop('share_owner', None)
        detail['code_owner'] = player
    else:
        detail.pop('code_owner', None)
        detail['share_owner'] = player


def _sharing(conn, engine, action, player, detail, args, account, account_connect, *, code_only):
    game = engine.game
    if action in ('share', 'unshare'):
        result = {'summary': TITLES[game] + ' · ' + summary(game, detail)}
        if not engine.supports_compare:
            return result
        if action == 'share':
            _grant_code(detail, player, _share_role(account), code_only=code_only)
            result['pair_code'] = detail['pair_code']
        else:
            for key in ('share_owner', 'code_owner', 'share_role', 'pair_code'):
                detail.pop(key, None)
        conn.execute(
            'UPDATE test_results SET result_detail=? WHERE player_id=? AND game=?',
            (json.dumps(detail, ensure_ascii=False), player, game),
        )
        return result
    if not engine.supports_compare:
        raise JsonRpcError(-32602, '本测评没有双人对测。')
    denied = JsonRpcError(-32003, '没有可用于本次对测的共享成绩。')
    target = args.get('player_id_b')
    if not isinstance(target, str) or not 1 <= len(target) <= 70:
        raise denied
    by_code = re.fullmatch(r'pair-[a-zA-Z0-9_-]{24}', target)
    if by_code:
        row = conn.execute(
            """SELECT player_id,result_detail FROM test_results WHERE game=?
            AND json_extract(result_detail,'$.pair_code')=?
            AND coalesce(json_extract(result_detail,'$.share_owner'), json_extract(result_detail,'$.code_owner'))=player_id""",
            (game, target),
        ).fetchone()
        if not row:
            raise denied
        other, other_detail = row[0], json.loads(row[1])
        if other.startswith('guest:') and other_detail.get('share_role') != 'guest':
            raise denied
    else:
        if not account:
            raise denied
        other = target
    if not (by_code and other.startswith('guest:')):
        with account_connect() as db:
            name, sep, slot = other.partition(':')
            if sep and slot not in ('2', '3', '4', '5'):
                raise denied
            key = 'id' if re.fullmatch('[1-9][0-9]{0,17}', name) else 'username'
            user = db.execute(
                f'SELECT id,is_ai FROM toy_users WHERE {key}=? AND deleted_at IS NULL', (name,)
            ).fetchone()
            if not user or (sep and not user[1]):
                raise denied
            canonical = str(user[0]) + (sep + slot if sep else '')
            if by_code and canonical != other:
                raise denied
            if not by_code:
                if bool(account.get('is_ai')) == bool(user[1]):
                    raise denied
                ids = (account['id'], user[0]) if user[1] else (user[0], account['id'])
                if not db.execute(
                    'SELECT 1 FROM user_bindings WHERE human_user_id=? AND ai_user_id=?', ids
                ).fetchone():
                    raise denied
                row = conn.execute(
                    'SELECT result_detail FROM test_results WHERE game=? AND player_id=?', (game, canonical)
                ).fetchone()
                other_detail = json.loads(row[0]) if row else {}
                if other_detail.get('share_owner') != canonical:
                    raise denied
            if other_detail.get('share_role') != ('ai' if user[1] else 'human'):
                raise denied
    # Guest storage keys double as guest credentials. Never include either owner's key in a shared report.
    data = engine.scoring.build_compare_data(
        'A', detail['result_value'], detail, 'B', other_detail['result_value'], other_detail
    )
    if game == 'lbti':
        data['description'] = engine.scoring.format_compare(data)
    return dict(
        ok=True,
        comparison=True,
        complete=True,
        game=game,
        result=engine.scoring.format_compare(data),
        result_data={'kind': game + '_compare', **data},
    )

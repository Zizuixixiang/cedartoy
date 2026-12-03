"""Branch-aware FWTI lifecycle using the shared session and result tables."""
import json
import time

from scale_test_engine import JsonRpcError
from . import fwti
from .common import ProfileEngine


class FwtiEngine(ProfileEngine):
    def _build_tools(self):
        tools = super()._build_tools()
        answer = next(t for t in tools if t['name'] == 'fwti_answer')
        answer['inputSchema']['properties']['question_id'] = {
            'type': 'integer', 'description': '传已答原题 ID 可改答；0 是感情状态。'}
        return tools

    def _format_question(self, mode, questions, index):
        if len(questions) == 1:
            return (f'【{self.title} · 前置题 · 原题 ID 0】\n{self.prompt}\n{fwti.META["text"]}\n'
                    + '\n'.join(f"{o['value']}. {o['text']}" for o in fwti.META['options'])
                    + '\n请用 fwti_answer 选择状态。')
        text = super()._format_question(mode, questions, index)
        return f"原题 ID {questions[index]['id']}\n{text}"

    def _format_fast_batch(self, mode, questions, start_index):
        if len(questions) == 1:
            return (f'【{self.title} · 前置题】\n{self.prompt}\n{fwti.META["text"]}\n'
                    + '\n'.join(f"{o['value']}. {o['text']}" for o in fwti.META['options'])
                    + '\n请用 fwti_answer_batch 提交一项；选定状态后会显示该路径的题目。')
        return super()._format_fast_batch(mode, questions, start_index)

    def answer(self, arguments):
        return self._submit(arguments, [self._coerce_answer(arguments.get('answer'))], batch=False)

    def answer_batch(self, arguments):
        raw = arguments.get('answers')
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = None
        if not isinstance(raw, list) or not raw:
            raise JsonRpcError(-32602, 'answers 必须是非空数组。')
        return self._submit(arguments, [self._coerce_answer(v) for v in raw], batch=True)

    def _submit(self, arguments, values, *, batch):
        player = self._require_player_id(arguments, 'player_id')
        now = time.time()
        with self._connect() as conn:
            self._init_db(conn)
            conn.execute('BEGIN IMMEDIATE')
            self._cleanup_expired(conn, now)
            row = conn.execute('SELECT mode, answers FROM test_sessions WHERE game=? AND player_id=?',
                               (self.game, player)).fetchone()
            if row is None:
                self._raise_no_active_session(conn, player)
            mode, raw = row
            state = json.loads(raw)
            # start() uses the shared engine's empty list. Keep revision metadata private.
            answers = state['answers'] if isinstance(state, dict) else state
            retreats = state['retreat_count'] if isinstance(state, dict) else 0
            path = fwti.question_path(answers[0] if answers else None)
            qid = arguments.get('question_id')
            if qid is not None:
                ids = [q['id'] for q in path]
                if batch or type(qid) is not int or qid not in ids or ids.index(qid) > len(answers):
                    raise JsonRpcError(-32602, 'question_id 须为当前题或当前路径中已答题的原题 ID。')
                index = ids.index(qid)
            else:
                index = len(answers)
            revising = index < len(answers)
            if not revising and batch != self.questions.is_fast_mode(mode):
                raise JsonRpcError(-32602, f'请使用 {mode} 模式对应的答题方式。')
            expected = len(path) - index if batch else 1
            if len(values) != expected:
                raise JsonRpcError(-32602, f'本批须提交 {expected} 个答案。')
            for q, value in zip(path[index:], values):
                self._validate_question_answer(q, value)
            if revising:
                if answers[index] != values[0]:
                    if index == 0:
                        answers = values[:]  # Changed context invalidates all subsequent answers.
                    else:
                        answers[index] = values[0]
                        retreats += 1
            else:
                answers.extend(values)
            path = fwti.question_path(answers[0])
            if len(answers) == len(path):
                result = fwti.score(path, answers, retreats)
                return self._store_report(conn, player, mode, result, now)
            conn.execute(
                'UPDATE test_sessions SET answers=?, current_question=?, last_active=? WHERE game=? AND player_id=?',
                (json.dumps({'answers': answers, 'retreat_count': retreats}), len(answers), now, self.game, player))
            if self.questions.is_fast_mode(mode):
                return self._format_fast_batch(mode, path, len(answers))
            return self._format_question(mode, path, len(answers))

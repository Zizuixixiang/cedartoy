"""Adapters for the existing ScaleTestEngine question, result and compare contracts."""
import json
from pathlib import Path

from scale_test_engine import ScaleTestEngine


def load_data(game):
    return json.loads((Path(__file__).parent / 'data' / f'{game}.json').read_text(encoding='utf-8'))


def options(labels, start=1):
    return [{'value': i, 'text': label} for i, label in enumerate(labels, start)]


def validate(questions, answers):
    if len(questions) != len(answers):
        raise ValueError(f'需要完整的 {len(questions)} 个答案。')
    for question, value in zip(questions, answers):
        if type(value) is not int or not any(o['value'] == value for o in question['options']):
            raise ValueError(f'题目 {question["id"]} 的选项无效。')


class Questions:
    VALID_MODES = ('full', 'full_fast')

    def __init__(self, items, batch_size=None):
        self.items = items
        self.FAST_BATCH_SIZE_MAX = batch_size or len(items)

    def get_questions(self, mode):
        if mode not in self.VALID_MODES:
            raise ValueError('无效模式')
        return self.items

    def is_fast_mode(self, mode):
        return mode == 'full_fast'

    def fast_batch_size(self, mode):
        return self.FAST_BATCH_SIZE_MAX


class Scoring:
    def __init__(self, module):
        self.module = module

    def score_answers(self, questions, answers):
        validate(questions, answers)
        return self.module.score(questions, answers)

    def format_result(self, mode, result):
        return self.module.report(result)

    def format_stored_result(self, mode, result_value, detail, completed_at_label):
        return self.module.report({**detail, 'result_value': result_value}) + f'\n完成于 {completed_at_label}'

    def build_compare_data(self, id_a, a, detail_a, id_b, b, detail_b):
        from . import lbti

        data = {'player_a': {'player_id': id_a, 'code': a}, 'player_b': {'player_id': id_b, 'code': b},
                'pair': self.module.pair(a, b)}
        if self.module is lbti:
            from .lbti_pair_analysis import analyze
            data['analysis'] = analyze(data['pair'], detail_a, detail_b)
        return data

    def format_compare(self, data):
        text = self.module.pair_report(data['pair'])
        if 'analysis' in data:
            from .lbti_pair_analysis import format_analysis
            text += '\n' + format_analysis(data['analysis'])
        return text


class ProfileEngine(ScaleTestEngine):
    """Persist reports without adding the fixed engine's same-type population footer."""

    def _store_report(self, conn, player_id, mode, result, now):
        code = result['result_value']
        detail = {k: v for k, v in result.items() if k != 'result_value'}
        detail['mode'] = mode
        conn.execute("""
            INSERT INTO test_results (player_id, game, result_value, result_detail, completed_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(player_id, game) DO UPDATE SET result_value=excluded.result_value,
                result_detail=excluded.result_detail, completed_at=excluded.completed_at
        """, (player_id, self.game, code, json.dumps(detail, ensure_ascii=False), now))
        conn.execute("DELETE FROM test_sessions WHERE player_id=? AND game=?", (player_id, self.game))
        return self.scoring.format_result(mode, result) + f'\n存档身份：{player_id}'

    def _finish_test(self, conn, player_id, mode, questions, answers, now):
        return self._store_report(conn, player_id, mode, self.scoring.score_answers(questions, answers), now)

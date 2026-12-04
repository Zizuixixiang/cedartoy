from itertools import product
import re
import unittest

from open_personality_tests import lbti, score_answers
from open_personality_tests.common import Scoring
from open_personality_tests.lbti_pair_analysis import RISKS, RISK_PRACTICES, TOPICS
from tests_toy.test_open_personality_tests import lbti_answers


def compare(a, b):
    return Scoring(lbti).build_compare_data('A', a['result_value'], a, 'B', b['result_value'], b)


def sheet(values):
    # Each dimension has two questions with options 1..4.
    answers = [v for n in values for v in (n // 2, n - n // 2)]
    return score_answers('lbti', answers)


class PairAnalysisTests(unittest.TestCase):
    def test_every_ordered_pair_from_real_answers(self):
        results = {t['code']: score_answers('lbti', lbti_answers(t['pattern'])) for t in lbti.DATA['standard']}
        results['SCHRODINGER'] = score_answers('lbti', lbti_answers('LLLHHHMLHH'))
        self.assertEqual(set(results), set(lbti.TYPES))
        for a, b in product(results, repeat=2):
            with self.subTest(a=a, b=b):
                data = compare(results[a], results[b])
                self.assertEqual(data['pair'], lbti.pair(a, b))
                info = data['analysis']
                self.assertEqual(info['basis'], '双方答卷十维得分')
                self.assertEqual(info['dimensions'], [
                    dict(name=lbti.DIMS[d]['name'], a=results[a]['scores'][d], b=results[b]['scores'][d])
                    for d in lbti.ORDER])
                for key in ('fit', 'friction', 'advice'):
                    size = len(re.findall('[一-鿿]', info[key]))
                    self.assertTrue(100 <= size <= 160, (key, size))
                reverse = compare(results[b], results[a])['analysis']
                self.assertEqual(info['advice'], reverse['advice'])
                self.assertEqual(info['dimensions'], [
                    dict(name=row['name'], a=row['b'], b=row['a']) for row in reverse['dimensions']])
                report = Scoring(lbti).format_compare(data)
                self.assertNotIn('原表', report)
                self.assertNotIn('%', report)

    def test_same_type_with_different_scores(self):
        # Both retain the exact WHITEMOON pattern, even within the same L/H bands.
        base = sheet([2, 8, 2, 2, 8, 2, 8, 2, 2, 2])
        second = sheet([4, 8, 4, 4, 6, 4, 6, 4, 4, 4])
        self.assertEqual((base['result_value'], second['result_value']), ('WHITEMOON', 'WHITEMOON'))
        same, varied = compare(base, base)['analysis'], compare(base, second)['analysis']
        self.assertIn('争执', same['friction'])
        self.assertIn('同住', varied['friction'])
        self.assertNotEqual(same['advice'], varied['advice'])

    def test_high_risk_similarity_is_friction(self):
        for dim in ('A1', 'A2', 'B2', 'C1'):
            for high in (6, 8):
                with self.subTest(dim=dim, high=high):
                    values = dict.fromkeys(lbti.ORDER, 5)
                    values[dim] = high
                    a = sheet(values.values())
                    info = compare(a, a)['analysis']
                    self.assertIn(RISKS[dim, 1], info['friction'])
                    self.assertNotIn(TOPICS[dim].high, info['fit'])
                    self.assertIn(RISK_PRACTICES[dim], info['advice'])

    def test_neutral_opposite_and_swapped_roles(self):
        neutral = sheet([5] * 10)
        mid = compare(neutral, neutral)['analysis']
        self.assertIn('没有明显偏向', mid['fit'])
        self.assertIn('暂时看不出明显分歧', mid['friction'])
        low, high = sheet([2] * 10), sheet([8] * 10)
        for peer in (neutral, high):
            forward, reverse = (compare(x, y)['analysis'] for x, y in ((low, peer), (peer, low)))
            self.assertIn('你享受熟悉的约会安排', forward['fit'])
            self.assertIn('对方享受熟悉的约会安排', reverse['fit'])
            self.assertEqual(forward['dimensions'], [
                dict(name=d['name'], a=d['b'], b=d['a']) for d in reverse['dimensions']])
            self.assertEqual(forward['advice'], reverse['advice'])
            self.assertIn('你愿意在争执后先开口', forward['friction'])
            self.assertIn('对方愿意在争执后先开口', reverse['friction'])

    def test_within_band_difference_requires_two_actual_scores(self):
        scorer = Scoring(lbti)
        first = dict(scores={'B1': 8, 'M1': 2})
        second = dict(scores={'B1': 6, 'M1': 2})
        def info(peer):
            return scorer.build_compare_data('A', 'WHITEMOON', first, 'B', 'WHITEMOON', peer)['analysis']
        self.assertIn('你的倾向更明显', info(second)['friction'])
        self.assertNotIn('更明显', info(dict(levels={'B1': 'H', 'M1': 'L'}))['friction'])

    def test_historical_dimensions_and_unknown_fallback(self):
        scorer = Scoring(lbti)
        def historical(a, b, first='WHITEMOON', second='DAZI'):
            return scorer.build_compare_data('A', first, a, 'B', second, b)['analysis']

        for invalid in (None, [], {}, {'scores': '8'}, {'scores': {'C1': True, 'A1': 9, 'B2': '8'},
                                                         'levels': {'C1': [], 'M1': 'Z'}}):
            self.assertIn('双方类型原型', historical(invalid, {})['basis'])
        partial = {'scores': {'C1': 2, 'B1': 1}, 'levels': {'C1': 'H'}}
        both = historical(partial, {'levels': {'C1': 'H'}})
        self.assertIn('双方留存的答卷维度', both['basis'])
        self.assertIn('你愿意在争执后先开口，对方习惯在争执后等对方先开口', both['friction'])
        mixed = historical(partial, {}, second='COLDWAR')
        self.assertIn('对方 · 类型原型', mixed['basis'])
        self.assertEqual(both['friction'], mixed['friction'])
        self.assertTrue(all(d['a'] is None and d['b'] is None for d in historical({}, {})['dimensions']))
        self.assertEqual(mixed['dimensions'], [
            dict(name=lbti.DIMS[d]['name'], a=2 if d == 'C1' else None, b=None) for d in lbti.ORDER])
        self.assertEqual(both['dimensions'][lbti.ORDER.index('C1')], dict(name='冷战倾向', a=2, b='高'))
        disjoint = historical(partial, {'levels': {'M1': 'L'}})
        self.assertIn('类型原型', disjoint['basis'])
        self.assertEqual(disjoint['dimensions'][lbti.ORDER.index('M1')], dict(name='激情驱动', a=None, b='低'))
        for a, b, first, second in [(None, {}, 'SCHRODINGER', 'SCHRODINGER'),
                                    (partial, {}, 'WHITEMOON', 'SCHRODINGER')]:
            info = historical(a, b, first, second)
            self.assertIn('缺少双方可对照的维度', info['fit'])
            self.assertTrue(info['advice'])

    def test_all_seven_scores_and_private_detail_allowlist(self):
        # Only dimension totals survive, even with full answer/receipt metadata in the reports.
        for score in range(2, 9):
            own, other = sheet([score] * 10), sheet([10 - score] * 10)
            own.update(answers=['private'], receipt='private', not_a_dimension='private')
            other['scores']['private'] = 8
            data = compare(own, other)
            self.assertNotIn('private', str(data))
            self.assertEqual(data['analysis']['dimensions'], [
                dict(name=lbti.DIMS[d]['name'], a=score, b=10 - score) for d in lbti.ORDER])

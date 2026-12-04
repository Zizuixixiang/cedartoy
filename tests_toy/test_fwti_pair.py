"""FWTI pair contract, including authenticated Web and root MCP compare requests."""
import hashlib
import itertools
import json
import re
import unittest

from open_personality_tests import fwti
from tests_toy import test_personality_integration as integration
from tests_toy.test_open_personality_tests import fwti_answers


CASES = [('VOID', 'VOID', '86.70'), ('VOID', 'SFL', '73.35'), ('CHS', 'CNV', '61.55'),
         ('RBS', 'ANR', '105.55'), ('RBS', 'RBS', '115.10'), ('MAD', 'RAT', '-24.25')]


def profile_answers(code):
    if code == 'VOID':
        return fwti_answers(3, dict.fromkeys('CRAS', -2))
    if code == 'MAD':
        return fwti_answers(0, dict.fromkeys('CRAS', 2))
    if code == 'RAT':
        return [0] * 33
    if code in ('RBS', 'ANR'):
        dim = 'R' if code == 'RBS' else 'A'
        items = [q for q in fwti.question_path(0)[1:] if q['dimension'] == dim]
        return fwti_answers(selections={
            q['id']: next(o['value'] for o in q['options'] if o['score'] == 2) for q in items[:2]})
    return fwti_answers(dimension_scores={'CHS': {'C': 2}, 'CNV': {'C': -2}, 'SFL': {'S': -2}}[code])


def compare_profiles(server, a, b):
    for call, code in [(server.web, a), (server.mcp, b)]:
        answers = profile_answers(code)
        state = call('fwti', 'start', {'mode': 'full_fast'})
        for batch in (answers[:1], answers[1:]):
            state = call('fwti', 'answer_batch', {**server.meta(state), 'answers': batch})
    human = server.web('fwti', 'share', {})['pair_code']
    ai = server.mcp('fwti', 'share', {})['pair_code']
    web = server.web('fwti', 'compare', {'player_id_b': ai})
    mcp = server.mcp('fwti', 'compare', {'player_id_b': human})
    return web, mcp


class FwtiPairTests(unittest.TestCase):
    def test_all_pairs(self):
        codes = sorted(fwti.TYPES)
        self.assertEqual(len(codes), 16)
        original_fields = []
        distinct = [set(), set(), set()]
        for a, b in itertools.product(codes, repeat=2):
            with self.subTest(a=a, b=b):
                pair = fwti.pair(a, b)
                original_fields.append({k: pair[k] for k in ('a', 'b', 'score', 'matches')})
                self.assertEqual(pair['analysis'], fwti.pair(b, a)['analysis'])
                sections = pair['analysis']['sections']
                self.assertEqual([s['title'] for s in sections], ['合拍之处', '需要留意', '相处建议'])
                text = fwti.pair_report(pair)
                self.assertNotIn('credit', pair['analysis'])
                self.assertNotIn('原型与搭子原评来自', text)
                for seen, section in zip(distinct, sections):
                    note = section['text']
                    self.assertTrue(70 <= len(re.findall(r'[一-鿿]', note)) <= 130)
                    self.assertEqual(text.count(note), 1)
                    if a <= b:
                        # Changing just the names would still be the same reading.
                        seen.add(note.replace(fwti.TYPES[a]['name'], '').replace(fwti.TYPES[b]['name'], ''))
                    if 'match_side' in section:
                        self.assertIn(note + '\n' + section['label'] + ' · 原评\n', text)
                for match in pair['matches']:
                    for line in [match['summary'], *match['reasons']]:
                        self.assertEqual(text.count(line), 1)
                for side in ('best', 'worst'):
                    if not any(m['side'] == side for m in pair['matches']):
                        default = fwti.DATA['factors'][side]['default']
                        self.assertNotIn(default['summary'], text)
                        self.assertNotIn(default['reason'], text)

        self.assertEqual([len(seen) for seen in distinct], [136, 136, 136])

        # caaeb7a, all raw floats and directional match records (including original wording).
        raw = json.dumps(original_fields, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(),
                         '6d0456e4d66c641c6a315db97dc0fe13e5ea53e47b6e4cbdbb1d9c747fe41be3')

    def test_readings_follow_the_prototypes(self):
        cases = [
            ('VOID', 'VOID', ('独处', '等对方先开口')),
            ('VOID', 'SFL', ('表达喜欢都偏含蓄', '恋爱绝缘体更少主动', '心里的踏实程度', '周六一起吃碗面')),
            ('CHS', 'CNV', ('已读蒸发师', '邀约容易落到同一个人身上')),
            ('MAD', 'RAT', ('把担心收起来', '越急着靠近', '互为最糟搭子')),
            ('RBS', 'ANR', ('互为最佳搭子', '谁来邀约', '好消息')),
            ('RBS', 'RBS', ('临时要加班', '一起庆祝的晚上')),
            ('MAD', 'VOID', ('能试的交集很小', '下次由自己发邀请')),
        ]
        for a, b, phrases in cases:
            with self.subTest(a=a, b=b):
                text = fwti.pair_report(fwti.pair(a, b))
                for phrase in phrases:
                    self.assertIn(phrase, text)

    def test_web_and_mcp_compare(self):
        for a, b, score in CASES:
            with self.subTest(a=a, b=b):
                server = integration.PersonalityIntegrationTests()
                try:
                    server.setUp()
                    web, mcp = compare_profiles(server, a, b)
                finally:
                    server.doCleanups()
                pair = web['result_data']['pair']
                self.assertEqual((pair['a'], pair['b']), (a, b))
                self.assertEqual(format(pair['score'], '.2f'), score)
                self.assertEqual(web['result'], fwti.pair_report(pair))
                # The MCP player is the other participant, so the first line has reversed names.
                self.assertEqual(web['result'].splitlines()[1:], mcp['result'].splitlines()[1:])
                self.assertEqual(mcp['result'], fwti.pair_report(fwti.pair(b, a)))

"""Offline regressions for the pinned data. All persistence is in temporary directories."""
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import unittest

from cedar_backend.personality_reports import report_view
from open_personality_tests import GAMES, build_engine, format_result, get_intro, get_questions, score_answers
from open_personality_tests import fwti, ipip_big_five, kuma, lbti
from scale_test_engine import JsonRpcError


def lbti_answers(pattern):
    return [n for level in pattern.replace('-', '') for n in {'L': (1, 1), 'M': (2, 3), 'H': (4, 4)}[level]]


def fwti_answers(meta=0, dimension_scores=None, selections=None):
    answers = [meta]
    for q in fwti.question_path(meta)[1:]:
        score = (dimension_scores or {}).get(q['dimension'], 0)
        idx = next(o['value'] for o in q['options'] if o['score'] == score)
        answers.append((selections or {}).get(q['id'], idx))
    return answers


class LbtiTest(unittest.TestCase):
    def test_fixed_order_and_all_standard_prototypes(self):
        self.assertEqual([q['id'] for q in lbti.ITEMS], [f'q{i}' for i in range(1, 21)])
        self.assertEqual(len(lbti.DATA['standard']), 16)
        for t in lbti.DATA['standard']:
            r = score_answers('lbti', lbti_answers(t['pattern']))
            self.assertEqual((r['result_value'], r['similarity']), (t['code'], 100))
            self.assertIn(t['slogan'], format_result('lbti', r))
            self.assertFalse(r['hybrid'])

    def test_upstream_e2e_vectors(self):
        for n, code, similarity in [(1, 'HUOQI', 80), (2, 'HUOQI', 80), (3, 'BOOM', 70), (4, 'BOOM', 70)]:
            r = score_answers('lbti', [n] * 20)
            self.assertEqual((r['result_value'], r['similarity'], len(r['rankings'])), (code, similarity, 16))
        # scripts/e2e-test.js adversarial ten-dimensional pattern, in dimensions.order.
        r = score_answers('lbti', lbti_answers('LLLHHHMLHH'))
        self.assertEqual((r['result_value'], r['similarity'], r['secondary']), ('SCHRODINGER', 55, 'FEARW'))
        self.assertNotIn('你的天菜', format_result('lbti', r))

    def test_threshold_and_tie_break(self):
        r = score_answers('lbti', lbti_answers('LLLLLLHHHL'))
        self.assertEqual((r['similarity'], r['fallback'], r['hybrid']), (60, False, True))
        self.assertEqual((r['result_value'], r['secondary']), ('WHITEMOON', 'ANALYST'))
        for pair, level in [([2, 2], 'L'), ([2, 3], 'M'), ([3, 3], 'H')]:
            self.assertEqual(set(score_answers('lbti', pair * 10)['levels'].values()), {level})

    def test_directional_matches(self):
        for a, b in product(lbti.TYPES, repeat=2):
            m = lbti.pair(a, b)
            for src, dst, key in [(a, b, 'a_to_b'), (b, a, 'b_to_a')]:
                expected = '天菜' if dst in lbti.TYPES[src]['match_high'] else '毒药' if dst in lbti.TYPES[src]['match_low'] else '原表未列出'
                self.assertEqual(m[key], expected)
            report = lbti.pair_report(m)
            first, second = m['a_to_b'], m['b_to_a']
            name_a, name_b = lbti.TYPES[a]['cn'], lbti.TYPES[b]['cn']
            self.assertNotIn('score', m)
            title, *directions = report.splitlines()
            self.assertEqual(title, f'两位都是{name_a}' if a == b else f'{name_a}与{name_b}')
            if first == second:
                self.assertEqual(directions, [] if first == '原表未列出' else [f'互为「{first}」。'])
            else:
                expected = [f'{src}看{dst} · {relation}'
                            for src, dst, relation in ((name_a, name_b, first), (name_b, name_a, second))
                            if relation in ('天菜', '毒药')]
                self.assertEqual(directions, expected)
        p = lbti.pair('SEAKING', 'WHITEMOON')
        self.assertEqual((p['a_to_b'], p['b_to_a']), ('天菜', '原表未列出'))

    def test_two_different_listed_directions(self):
        # This combination of labels does not occur in the current lists.
        p = dict(a='WHITEMOON', b='DAZI', a_to_b='天菜', b_to_a='毒药')
        self.assertEqual(lbti.pair_report(p).splitlines(),
                         ['白月光型与搭子恋人', '白月光型看搭子恋人 · 天菜', '搭子恋人看白月光型 · 毒药'])


class FwtiTest(unittest.TestCase):
    def test_runtime_order_status_and_variants(self):
        self.assertEqual([q['id'] for q in get_questions('fwti')], [0])
        for meta, status in enumerate(('dating', 'ambiguous', 'crush', 'solo')):
            questions = fwti.question_path(meta)
            ids = [q['id'] for q in questions]
            if status == 'solo':
                self.assertEqual(ids, [i for i in range(38) if i not in (13, 21, 26, 27, 30)])
                self.assertEqual(questions[1]['options'][0]['text'], '挑一个直接发消息，手比脑子快')
            else:
                self.assertEqual(ids, list(range(33)))
            self.assertEqual(Counter(q['dimension'] for q in questions[1:]), dict.fromkeys('CRAS', 8))
            self.assertEqual(questions[1]['text'], fwti.DATA['items'][0]['variants'][status]['text'])
        self.assertEqual(len(fwti.DATA['items']), 37)

    def test_all_12_main_codes_from_real_answers(self):
        expected = {}
        for dim, codes in zip('CRAS', [('CHS', 'CMD', 'CNV'), ('RSO', 'RBS', 'RSU'),
                                        ('ACL', 'ANR', 'ADS'), ('SCA', 'SNT', 'SFL')]):
            for code, step in zip(codes, (2, 0, -2)):
                a = fwti_answers(dimension_scores={dim: step})
                if step == 0:
                    # Two positive items give +0.25, above ALL and below the +0.33 tier.
                    first_two = [q for q in fwti.question_path(0)[1:] if q['dimension'] == dim][:2]
                    for q in first_two:
                        a[q['id']] = next(o['value'] for o in q['options'] if o['score'] == 2)
                if code == 'SCA':
                    a[29] = 2  # Neutral Q29 removes one RAT signal; S is still dominant.
                expected[code] = a
        for code, a in expected.items():
            with self.subTest(code=code):
                r = score_answers('fwti', a)
                self.assertEqual((r['result_value'], r['closest']), (code, code))
                self.assertIn(fwti.TYPES[code]['advice'], format_result('fwti', r))

    def test_four_hidden_codes_and_threshold_precedence(self):
        dims_min = dict.fromkeys('CRAS', -2)
        dims_max = dict.fromkeys('CRAS', 2)
        for a, code in [(fwti_answers(3, dims_min), 'VOID'), (fwti_answers(0, dims_max), 'MAD'),
                        ([0] * 33, 'RAT'), (fwti_answers(), 'ALL')]:
            self.assertEqual(score_answers('fwti', a)['result_value'], code)
        self.assertEqual(score_answers('fwti', fwti_answers(0, dims_min))['result_value'], 'CNV')
        tags = Counter(rat=2, void=1, mad=1)
        self.assertEqual(fwti.classify(dict(C=-.4, R=0, A=-.3, S=0), 'solo', tags)[0], 'VOID')
        self.assertEqual(fwti.classify(dict(C=.2, R=0, A=.3, S=0), 'dating', tags)[0], 'RAT')
        for value, expected in [(.15, 'CMD'), (.1499, 'ALL'), (.33, 'CHS'), (-.33, 'CNV')]:
            self.assertEqual(fwti.classify(dict(C=value, R=value, A=0, S=0), 'dating', Counter())[0], expected)

    def test_titles_and_evidence(self):
        hits = set()
        for dims in [dict.fromkeys('CRAS', 2), dict.fromkeys('CRAS', -2)]:
            r = score_answers('fwti', fwti_answers(0, dims), retreat_count=3)
            hits.update(r['tags'])
            self.assertEqual([c['id'] for c in r['evidence']], [1, 9, 17, 25])
        self.assertEqual(hits, set(fwti.DATA['titles']) - {'virginMonument'})
        all_void = [q['id'] for q in fwti.DATA['items'] for o in q['options'] if o.get('tag') == 'void']
        self.assertEqual(all_void, [19])  # Two void tags required by the pinned predicate.
        self.assertNotIn('flipFlopper', score_answers('fwti', fwti_answers(), retreat_count=2)['tags'])

    def test_pair_outcomes(self):
        codes = list(fwti.TYPES)
        best = 'SNT ANR SFL SNT ANR SNT SNT RBS SFL RSO RBS RBS ACL CNV SNT CNV'.split()
        worst = 'RAT MAD MAD RAT MAD MAD RAT MAD MAD RAT MAD MAD RAT MAD MAD MAD'.split()
        for a, hi, lo in zip(codes, best, worst):
            m = fwti.fwti_pair.matches(a, fwti.DATA)
            self.assertEqual((m['best']['code'], m['worst']['code']), (hi, lo))
            for b in codes:
                self.assertEqual(fwti.fwti_pair.evaluate(a, b, fwti.DATA)['score'],
                                 fwti.fwti_pair.evaluate(b, a, fwti.DATA)['score'])
        self.assertAlmostEqual(fwti.pair('RBS', 'ANR')['score'], 105.55)
        self.assertAlmostEqual(fwti.pair('MAD', 'RAT')['score'], -24.25)
        matched = fwti.pair('MAD', 'RAT')['matches']
        self.assertEqual([(m['owner'], m['side']) for m in matched], [('MAD', 'worst'), ('RAT', 'worst')])
        self.assertIn('双方警觉都高', matched[0]['summary'])
        self.assertEqual(fwti.pair('CHS', 'CNV')['matches'], [])


class KumaTest(unittest.TestCase):
    def test_upstream_vectors_and_all_results(self):
        self.assertEqual([q['id'] for q in get_questions('kuma')], list(range(1, 21)))
        self.assertEqual(score_answers('kuma', [0] * 20)['result_value'], 'INFP')
        self.assertEqual(score_answers('kuma', [2, 2, 2, -2, -2] * 4)['result_value'], 'ESTJ')
        for code in kuma.TYPES:
            a = [2 if q['positive'] in code else -2 for q in kuma.ITEMS]
            r = score_answers('kuma', a)
            self.assertEqual(r['result_value'], code)
            self.assertIn(kuma.TYPES[code]['description'], format_result('kuma', r))
        self.assertEqual(len(kuma.TYPES), 16)

    def test_upstream_pair_and_all_combinations(self):
        self.assertEqual(kuma.TYPES['INTJ']['compatibility'], ['INFJ', 'ENFP'])
        p = kuma.pair('intj', 'infj')
        self.assertEqual((p['score'], p['mutual'], p['level']), (96, True, '格外合拍'))
        levels = set()
        for a, b in product(kuma.TYPES, repeat=2):
            p = kuma.pair(a, b)
            self.assertEqual(p['score'], kuma.pair(b, a)['score'])
            self.assertTrue(62 <= p['score'] <= 96)
            self.assertEqual(len(p['advice']), 3)
            me, you = kuma.TYPES[a], kuma.TYPES[b]
            hits = int(b in me['compatibility']) + int(a in you['compatibility'])
            g1, g2 = (kuma.GROUPS.index(t['group']) for t in (me, you))
            expected = min(96, 62 + (0, 16, 22)[hits] + (8 if g1 == g2 else kuma.AFFINITY[g1][g2]))
            self.assertEqual((p['score'], p['direct'], p['mutual']), (expected, hits > 0, hits == 2))
            self.assertEqual(p['level'], '格外合拍' if expected >= 88 else '相处相当舒服' if expected >= 78 else '慢慢培养默契')
            lines = kuma.pair_report(p).splitlines()
            self.assertEqual(len(lines), len(set(lines)))
            for t in (me, you):
                self.assertEqual(sum(t['loveStyle'] in line for line in lines), 1)
            if a == b:
                self.assertIn(f"两只{me['name']}", p['headline'])
                self.assertEqual(len(p['watchPoints']), 1)
            else:
                self.assertEqual(len(p['watchPoints']), 2)
                for t, note in zip((me, you), p['watchPoints']):
                    self.assertIn(t['subtitle'], note)
            levels.add(p['level'])
        self.assertEqual(levels, {'格外合拍', '相处相当舒服', '慢慢培养默契'})


class BigFiveTest(unittest.TestCase):
    # Independent transcription of signs in the official 50-item sample questionnaire.
    REVERSED = {2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 29, 30,
                32, 34, 36, 38, 39, 44, 46, 49}

    def test_all_items_against_official_key(self):
        self.assertEqual([q['id'] for q in ipip_big_five.ITEMS], list(range(1, 51)))
        for i, q in enumerate(ipip_big_five.ITEMS, 1):
            self.assertEqual(q['dimension'], ('E', 'A', 'C', 'ES', 'I')[(i - 1) % 5])
            self.assertEqual(q['reverse'], i in self.REVERSED)
            answers = [3] * 50
            answers[i - 1] = 5
            expected = dict.fromkeys(ipip_big_five.DIMENSIONS, 30)
            expected[q['dimension']] += -2 if i in self.REVERSED else 2
            self.assertEqual(score_answers('ipip_big_five', answers)['scores'], expected)

    def test_raw_score_bands_in_web_and_mcp_reports(self):
        game = 'ipip_big_five'
        boundaries = (10, 17, 18, 25, 26, 33, 34, 41, 42, 50)
        texts = {key: {} for key in ipip_big_five.DIMENSIONS}
        for offset in range(len(boundaries)):
            targets = {key: boundaries[(offset + i) % len(boundaries)] for i, key in enumerate(texts)}
            answers = []
            for i, question in enumerate(ipip_big_five.ITEMS):
                base, extra = divmod(targets[question['dimension']], 10)
                points = base + (i // 5 < extra)
                answers.append(6 - points if question['id'] in self.REVERSED else points)
            result = score_answers(game, answers)
            self.assertEqual(result['scores'], targets)
            traits = report_view(game, result)['traits']
            mcp = format_result(game, result)
            self.assertEqual(len(traits), 5)
            for key, trait in zip(targets, traits):
                name, definition = ipip_big_five.DIMENSIONS[key]
                value, text = trait['value'], trait['explanation']
                with self.subTest(key=key, value=value):
                    self.assertEqual((trait['label'], value), (name, targets[key]))
                    self.assertNotEqual(text, definition)
                    self.assertIn(f'{name} · {value} 分。{text}', mcp)
                    texts[key][value] = text

        for key, by_score in texts.items():
            with self.subTest(key=key):
                for low, high in zip(boundaries[::2], boundaries[1::2]):
                    self.assertEqual(by_score[low], by_score[high])
        self.assertEqual(len({text for by_score in texts.values() for text in by_score.values()}), 25)

    def test_extremes_and_order_fingerprint(self):
        for pos, neg, score in ((1, 5, 10), (5, 1, 50), (3, 3, 30)):
            answers = [neg if i in self.REVERSED else pos for i in range(1, 51)]
            self.assertEqual(set(score_answers('ipip_big_five', answers)['scores'].values()), {score})
        items = '\n'.join(q['original'] for q in ipip_big_five.ITEMS)
        self.assertEqual(hashlib.sha256(items.encode()).hexdigest(), 'f866672c2161fb1de5d0e911aa271a2af7283dcf3f4570124c3739d08c83aa34')


class EngineTest(unittest.TestCase):
    def test_input_validation_and_public_content(self):
        for game in GAMES:
            qs = get_questions(game, 0)
            self.assertEqual(set(qs[0]), {'id', 'text', 'options'})
            for opt in qs[0]['options']:
                self.assertLessEqual(set(opt), {'value', 'text', 'label'})
            values = [q['options'][0]['value'] for q in qs]
            for bad in ([], values[:-1], values + [1], [True] + values[1:], values[:-1] + [100]):
                with self.subTest(game=game), self.assertRaises(ValueError):
                    score_answers(game, bad)

    def test_full_and_fast_results_reload_and_compare(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / 'sessions.db'
            for game in GAMES:
                qs = get_questions(game, 0)
                answers = [q['options'][0]['value'] for q in qs]
                expected = format_result(game, score_answers(game, answers))
                for mode, player in [('full', 'guest:openA'), ('full_fast', 'guest:openB')]:
                    e = build_engine(game, db)
                    e.start(dict(player_id=player, mode=mode))
                    if mode == 'full':
                        for value in answers:
                            text = e.answer(dict(player_id=player, answer=value))
                    else:
                        if game == 'fwti':
                            e.answer_batch(dict(player_id=player, answers=answers[:1]))
                        text = e.answer_batch(dict(player_id=player, answers=answers[1:] if game == 'fwti' else answers))
                    self.assertIn(expected, text)
                    self.assertIn(expected, build_engine(game, db).get_result(dict(player_id=player)))
                    if game == 'ipip_big_five':
                        self.assertNotIn('同型', text)
                if game == 'ipip_big_five':
                    self.assertNotIn('ipip_big_five_compare', [tool['name'] for tool in e.tools])
                else:
                    cmp = e.compare_data(dict(player_id_a='guest:openA', player_id_b='guest:openB'))
                    self.assertTrue(cmp['text'])
                    self.assertNotIn('evidence', cmp['data'])

    def test_mcp_lifecycle_uses_the_authenticated_slot_supplied_by_host(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / 'sessions.db'
            engine = build_engine('fwti', lambda: db)

            def call(name, player, **kwargs):
                return engine.handle_mcp({'method': 'tools/call', 'id': 1, 'params': {
                    'name': 'fwti_' + name, 'arguments': {'player_id': player, **kwargs}}})['result']

            for player, meta in [('42', 0), ('42:2', 3)]:
                call('start', player, mode='full_fast')
                quiz = call('answer_batch', player, answers=[meta])['content'][0]['text']
                self.assertIn(get_questions('fwti', meta)[1]['text'], quiz)
            self.assertIn('我全都要', call('answer_batch', '42', answers=fwti_answers()[1:])['content'][0]['text'])
            self.assertTrue(call('get_result', '42:2')['isError'])
            call('answer_batch', '42:2', answers=fwti_answers(3, dict.fromkeys('CRAS', -2))[1:])
            self.assertIn('恋爱绝缘体', call('get_result', '42:2')['content'][0]['text'])
            for game in GAMES:
                intro = get_intro(game)
                self.assertTrue(all(intro[k] for k in ('title', 'author', 'license', 'url', 'version')))

    def test_meta_change_edits_and_atomic_rollback(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / 'sessions.db'
            player = 'guest:openFwti'
            e = build_engine('fwti', db)
            args = {'player_id': player}
            e.start(dict(args, mode='full'))
            e.answer(dict(args, answer=0))
            e.answer(dict(args, answer=0))
            for val in (1, 2, 0, 0):
                e.answer(dict(args, question_id=1, answer=val))
            e = build_engine('fwti', db)
            nxt = e.answer(dict(args, question_id=0, answer=3))
            self.assertIn('原题 ID 1\n', nxt)
            self.assertIn('凌晨十二点突然想联系一个人', nxt)
            with self.assertRaises(JsonRpcError):
                e.answer(dict(args, question_id=13, answer=2))
            for idx in fwti_answers(3)[1:]:
                e.answer(dict(args, answer=idx))
            _, detail, _ = e._load_result(player)
            self.assertEqual((detail['retreat_count'], detail['status']), (3, 'solo'))
            self.assertIn('flipFlopper', detail['tags'])
            e.start(dict(args, mode='full_fast'))
            with self.assertRaises(JsonRpcError):
                e.answer_batch(dict(args, answers=[3] + [0] * 32))
            e.answer_batch(dict(args, answers=[3]))
            with self.assertRaises(JsonRpcError):
                e.answer_batch(dict(args, answers=[0] * 31 + [4]))
            self.assertIn('我全都要', e.answer_batch(dict(args, answers=fwti_answers(3)[1:])))

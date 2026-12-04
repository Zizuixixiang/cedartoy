"""Innei's v3 quiz. Runtime option values are the original zero-based indices."""
from collections import Counter
from math import floor

from .common import load_data
from . import fwti_pair

TITLE = 'FWTI 恋爱废物人格'
SOURCE = dict(author='Innei', license='MIT',
              version='c9bd961758b6adae0442c6f102e5b6398353f55d',
              url='https://github.com/Innei/FWTI')
PROMPT = '按你自己或人设的日常反应作答。先选感情状态，再领你的 32 道题。'
DATA = load_data('fwti')
TYPES = DATA['types']
FAMILIES = {'C': ('CHS', 'CMD', 'CNV'), 'R': ('RSO', 'RBS', 'RSU'),
            'A': ('ACL', 'ANR', 'ADS'), 'S': ('SCA', 'SNT', 'SFL')}
DIMS = {'C': ('接触主动', '追', '避'), 'R': ('情绪调节', '暴', '闷'),
        'A': ('黏附需求', '黏', '离'), 'S': ('安全感', '疑', '佛')}
STATUSES = tuple(o['meta'] for o in DATA['meta']['options'])
SOLO_EXCLUDED = {13, 21, 26, 27, 30}


def resolve(q, status):
    variant = q.get('variants', {}).get(status, {})
    texts = variant.get('options', [])
    opts = [{**o, 'value': i, 'text': texts[i] if i < len(texts) and texts[i] is not None else o['text']}
            for i, o in enumerate(q['options'])]
    return {'id': q['id'], 'dimension': q['dimension'], 'text': variant.get('text', q['text']), 'options': opts}


META = resolve(DATA['meta'], None)
ITEMS = [META]


def question_path(meta_answer=None):
    if meta_answer is None:
        return [META]
    if type(meta_answer) is not int or not 0 <= meta_answer < len(STATUSES):
        raise ValueError('请先选择有效的感情状态。')
    status = STATUSES[meta_answer]
    bank = DATA['items']
    branch = [q for q in bank if q['id'] not in SOLO_EXCLUDED] if status == 'solo' else [q for q in bank if q['id'] <= 32]
    return [META] + [resolve(q, status) for q in branch]


def classify(ratio, status, tags):
    dom = max(FAMILIES, key=lambda dim: abs(ratio[dim]))
    v = ratio[dom]
    closest = FAMILIES[dom][0 if v >= .33 else 2 if v <= -.33 else 1]
    c, r, a, s = (ratio[k] for k in 'CRAS')
    if status == 'solo' and c <= -.4 and a <= -.3 and tags['void'] >= 1:
        code = 'VOID'
    elif min(s, r, a) >= .4 and tags['mad'] >= 1:
        code = 'MAD'
    elif tags['rat'] >= 2 and c <= .2 and a <= .3:
        code = 'RAT'
    elif abs(v) < .15:
        code = 'ALL'
    else:
        code = closest
    return code, closest


def hidden_titles(indices, ratio, status, tags, retreats):
    i = indices.get
    active = {
        'cyberReconciler': (i(27), i(26), i(32)) == (0, 2, 2),
        'overDense': (i(9), i(10), i(15)) == (0, 2, 0),
        'flipFlopper': retreats >= 3,
        'tooDilute': max(ratio[k] for k in 'CRA') <= -.3,
        'humanATM': (i(1), i(3), i(7), i(8)) == (0, 0, 0, 2),
        'soBeIt': (i(28), i(30), i(32)) == (0, 0, 0),
        'momentsPerformer': (i(21), i(4)) == (0, 2),
        'mouthStubborn': (i(9), i(12), i(15)) == (2, 0, 2),
        'virginMonument': status == 'solo' and tags['void'] >= 2,
        'yearBurnout': (i(25), i(29), i(31)) == (0, 0, 0),
    }
    return [key for key, hit in active.items() if hit]


_ATTACHMENT = {
    (True, True): ('焦虑-回避混合型', '安全感偏疑，同时黏附需求偏离；既会警觉关系风险，也会用拉开距离来保护自己。'),
    (True, False): ('焦虑型', '安全感偏疑，但并未明显抗拒亲密；更容易需要确认、回应和关系仍然稳定的证据。'),
    (False, True): ('回避型', '黏附需求偏离，安全警觉未明显升高；更需要个人空间，亲密过密时容易感到负荷。'),
    (False, False): ('安全型', '安全警觉未明显升高，也未明显抗拒亲密；整体更接近能信任关系、也能保留边界的模式。'),
}


def score(questions, answers, retreat_count=0):
    if not answers or [q['id'] for q in questions] != [q['id'] for q in question_path(answers[0])] or len(answers) != 33:
        raise ValueError('请按所选前置状态提交该路径的完整答案。')
    status = STATUSES[answers[0]]
    sums, counts, tags = Counter(), Counter(), Counter()
    evidence, selected = [], {}
    for q, idx in zip(questions[1:], answers[1:]):
        dim = q['dimension']
        opt = q['options'][idx]
        selected[q['id']] = idx
        sums[dim] += opt['score'] / 2
        counts[dim] += 1
        if 'tag' in opt:
            tags[opt['tag']] += 1
        if q['id'] in (1, 9, 17, 25):
            evidence.append(dict(id=q['id'], dim=dim, question=q['text'], answer=opt['text'], score=opt['score']))
    ratio = {k: sums[k] / counts[k] for k in FAMILIES}
    code, closest = classify(ratio, status, tags)
    anxious, avoidant = ratio['S'] >= .33, ratio['A'] <= -.33
    label, summary = _ATTACHMENT[anxious, avoidant]
    attachment = dict(label=label, summary=summary, attachment=ratio['A'], security=ratio['S'],
                      rule=('S ≥ 0.33' if anxious else 'S < 0.33') + ' 且 ' +
                           ('A ≤ -0.33' if avoidant else 'A > -0.33'))
    return dict(result_value=code, closest=closest, attachment=attachment, scores=ratio, raw=dict(sums), counts=dict(counts),
                status=status, tied=[k for k in FAMILIES if ratio[k] == 0], evidence=evidence,
                tags=hidden_titles(selected, ratio, status, tags, retreat_count), retreat_count=retreat_count,
                matches=fwti_pair.matches(code, DATA))


def pair(a, b):
    evaluation = fwti_pair.evaluate(a, b, DATA)
    result = {'a': a, 'b': b, 'score': evaluation['score'], 'matches': []}
    for owner, other in ((a, b), (b, a)):
        for side, choice in fwti_pair.matches(owner, DATA).items():
            if choice['code'] == other:
                result['matches'].append({'owner': owner, 'side': side, **choice})
    result['analysis'] = fwti_pair.analysis(evaluation, result['matches'], DATA)
    return result


def pair_report(p):
    lines = [f"{TYPES[p['a']]['name']} × {TYPES[p['b']]['name']} · 原型配对分 {p['score']:.2f}"]
    lines.append(p['analysis']['credit'])
    for section in p['analysis']['sections']:
        lines.append(section['title'])
        if 'match_side' in section:
            match = next(m for m in p['matches'] if m['side'] == section['match_side'])
            lines.extend([section['label'], match['summary'], *match['reasons']])
        if 'text' in section:
            lines.append(section['text'])
    return '\n'.join(lines)


def report(result):
    code = result['result_value']
    t = TYPES[code]
    hidden = code != result['closest']
    lines = [f"{TITLE} · {t['name']}（{code} · {t['engName']}）", t['tagline'],
             f"恋爱废物指数 · {t['wasteLevel']}　关键词 · {t['cnSlang']}", t['description']]
    if hidden:
        lines.append(f"隐藏人格 · 最接近的主型是{TYPES[result['closest']]['name']}（{result['closest']}）")
    if code == 'ALL':
        lines.append('你的四维都接近零，在恋爱场上像一面镜子，照见谁就像谁。')
    lines.extend(['你的日常', *t['traits'], '口头禅', *t['catchphrases'], t['advice']])
    for dim, value in result['scores'].items():
        label, pos, neg = DIMS[dim]
        strength = ('偏强' if value >= .5 else '偏正' if value >= .15 else
                    '偏弱' if value <= -.5 else '偏负' if value <= -.15 else '基本持平')
        lines.append(f"{label}（{pos}／{neg}） · {strength}（{floor(abs(value) * 100 + .5)}）")
    for card in result['evidence']:
        lines.append(f"{DIMS[card['dim']][0]} · {card['question']}\n你选了「{card['answer']}」（{card['score']:+d}）。")
    attachment = result['attachment']
    lines.extend([f"依恋倾向近似 · {attachment['label']}（{attachment['rule']}）", attachment['summary']])
    for key in result['tags']:
        title = DATA['titles'][key]
        lines.append(f"附加称号 · {title['name']}　{title['description']}")
    for side, label in [('best', '最佳搭子'), ('worst', '最糟搭子')]:
        match = result['matches'][side]
        lines.extend([f"{label} · {TYPES[match['code']]['name']}（{match['code']}）", match['summary'], *match['reasons']])
    return '\n'.join(lines)

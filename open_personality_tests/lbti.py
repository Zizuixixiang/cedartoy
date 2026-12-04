"""LBTI scoring, ranked matches and directional type lists."""
from .common import load_data

TITLE = 'LBTI 恋爱脑分型'
SOURCE = dict(author='YOU-k / LBTI contributors；引擎源自 pingfanfan/SBTI', license='MIT',
              version='6624cbf06c08b7857621487b82138137313c06aa',
              url='https://github.com/YOU-k/lbti')
PROMPT = '按自身或人设选择最贴近你的反应。恋爱脑分型是一款娱乐测试。'
DATA = load_data('lbti')
ITEMS = [{**q, 'options': [{'value': o['value'], 'text': o['label']} for o in q['options']]}
         for q in DATA['questions']]
ORDER = DATA['dimensions']['order']
DIMS = DATA['dimensions']['dims']
TYPES = {t['code']: t for t in DATA['standard'] + DATA['special']}


def score(questions, answers):
    scores = dict.fromkeys(ORDER, 0)
    for q, value in zip(questions, answers):
        scores[q['dim']] += value
    thresholds = DATA['scoring']['levelThresholds']
    levels = {d: 'L' if n <= thresholds['L'][1] else 'H' if n >= thresholds['H'][0] else 'M'
              for d, n in scores.items()}
    numeric = DATA['scoring']['levelNumeric']
    rankings = []
    for t in DATA['standard']:
        diffs = [abs(numeric[levels[d]] - numeric[char])
                 for d, char in zip(ORDER, t['pattern'].replace('-', ''))]
        distance = sum(diffs)
        rankings.append(dict(code=t['code'], distance=distance, exact=diffs.count(0),
                             similarity=100 - 5 * distance))
    rankings.sort(key=lambda r: (r['distance'], -r['exact'], -r['similarity']))
    best = rankings[0]
    fallback = best['similarity'] < DATA['scoring']['fallbackThreshold']
    pattern = TYPES[best['code']]['pattern'].replace('-', '')
    matches = []
    for i, d in enumerate(ORDER):
        if pattern[i] == levels[d]:
            shared = sum(t['pattern'].replace('-', '')[i] == levels[d] for t in DATA['standard'])
            matches.append((shared, levels[d] == 'M', i, d))
    return dict(result_value='SCHRODINGER' if fallback else best['code'], scores=scores,
                levels=levels, rankings=rankings, fallback=fallback, similarity=best['similarity'],
                secondary=rankings[0 if fallback else 1]['code'],
                hybrid=not fallback and best['similarity'] == rankings[1]['similarity'],
                decisive=[d for *_, d in sorted(matches)[:3]])


def pair(a, b):
    def relation(src, dst):
        t = TYPES[src]
        if dst in t['match_high']:
            return '天菜'
        if dst in t['match_low']:
            return '毒药'
        return '原表未列出'
    return {'a': a, 'b': b, 'a_to_b': relation(a, b), 'b_to_a': relation(b, a)}


def pair_report(p):
    a, b = TYPES[p['a']]['cn'], TYPES[p['b']]['cn']
    title = f"两位都是{a}" if p['a'] == p['b'] else f"{a}与{b}"
    first, second = p['a_to_b'], p['b_to_a']
    if first == second:
        if first in ('天菜', '毒药'):
            return f"{title}\n互为「{first}」。"
        return title
    lines = [title]
    for viewer, other, relation in ((a, b, first), (b, a, second)):
        if relation in ('天菜', '毒药'):
            lines.append(f"{viewer}看{other} · {relation}")
    return '\n'.join(lines)


def report(result):
    t = TYPES[result['result_value']]
    lines = [f"{TITLE} · {t['cn']}（{t['code']}）", t['intro'], t['desc'], t['slogan'], t['warning']]
    runner = TYPES[result['secondary']]
    if result['fallback']:
        lines.append(f"最接近的标准型 · {runner['cn']}，相似度 {result['similarity']}%")
    else:
        lines.append(f"原型相似度 {result['similarity']}% · 次匹配 {runner['cn']} {result['rankings'][1]['similarity']}%")
        if result['hybrid']:
            lines.append(f"你在两个型之间 · {t['cn']} × {runner['cn']}")
        if result['rankings'][1]['similarity'] >= 55:
            lines.extend([runner['intro'], runner['desc'], runner['slogan'], runner['warning']])
        for label, key in [('天菜', 'match_high'), ('毒药', 'match_low')]:
            lines.append(label + ' · ' + '、'.join(TYPES[c]['cn'] for c in t[key]))
    lines.append('关键维度')
    for d in result['decisive']:
        level = result['levels'][d]
        hint = {'L': DIMS[d]['lo'], 'M': '介于两端之间', 'H': DIMS[d]['hi']}[level]
        lines.append(f"{DIMS[d]['name']} {level} · {hint}")
    lines.append('十维得分 · ' + '、'.join(f"{DIMS[d]['name']} {result['scores'][d]}（{result['levels'][d]}）" for d in ORDER))
    lines.append('相似度前五 · ' + '、'.join(f"{TYPES[r['code']]['cn']} {r['similarity']}%" for r in result['rankings'][:5]))
    return '\n'.join(lines)

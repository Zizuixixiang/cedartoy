"""FWTI v3 same-generation prototype comparison, from src/logic/compatibility.ts."""
from .fwti_pair_readings import readings


def evaluate(a, b, data):
    va, vb = (data['prototypes'][code] for code in (a, b))
    axes = ('GD', 'ZR', 'NL', 'YF')
    center = [(va[k] + vb[k]) / 2 for k in axes]
    gd, zr, nl, yf = [abs(va[k] - vb[k]) for k in axes]
    volatility = va['volatility'] + vb['volatility']
    hyper = min(va['YF'], vb['YF']) > .6
    pursue = any(chaser['GD'] > .6 and chaser['NL'] > .4 and other['GD'] < -.6 and other['NL'] < -.4
                 for chaser, other in ((va, vb), (vb, va)))
    score = 100
    for v, target, weight in zip(center, (.15, 0, .1, -.5), (10, 7, 8, 14)):
        score -= weight * abs(v - target)
    for diff, weight in zip((gd, zr, nl, yf), (8, 7, 10, 12)):
        score -= weight * diff
    if hyper:
        score -= 16
    if pursue:
        score -= 16
    for key, penalty in [('ZR', 8), ('NL', 10)]:
        if max(va[key], vb[key]) > .6 and min(va[key], vb[key]) < -.6:
            score -= penalty
    if center[3] <= -.4:
        score += 6
    for diff, reward in ((gd, 3), (zr, 4), (nl, 5)):
        if diff <= .4:
            score += reward
    score -= volatility * 5

    best = dict(lowSharedVigilance=center[3] <= -.4, alignedCloseness=nl <= .4,
                alignedPacing=gd <= .4 and nl <= .4, alignedExpression=zr <= .4,
                alignedSecurityThreshold=yf <= .5, lowVolatility=volatility <= .9)
    worst = dict(dualHyperactivation=hyper, pursueWithdraw=pursue, closenessGap=nl > 1.2,
                 securityGap=yf > 1.1, expressionGap=zr > 1.2, initiativeGap=gd > 1.2,
                 highVolatility=volatility > 1.4)
    result = {'a': a, 'b': b, 'score': score, 'active': {}}
    for side, flags in (('best', best), ('worst', worst)):
        copy = data['factors'][side]
        active = sorted((k for k in flags if flags[k]), key=lambda k: -copy[k]['weight'])
        result['active'][side] = active
        factors = [copy[k] for k in active] or [copy['default']]
        result[side] = {'summary': factors[0]['summary'], 'reasons': [f['reason'] for f in factors[:3]]}
    return result


def matches(code, data):
    candidates = [evaluate(code, other, data) for other in data['types'] if other != code]
    best = min(candidates, key=lambda p: (-p['score'], p['b']))
    worst = min(candidates, key=lambda p: (p['score'], p['b']))
    return {side: {'code': p['b'], 'score': p['score'], **p[side]}
            for side, p in (('best', best), ('worst', worst))}


def analysis(evaluation, matches, data):
    common, caution, advice = readings(evaluation['a'], evaluation['b'], data)
    sections = []
    for side, title, note in [('best', '合拍之处', common),
                              ('worst', '需要留意', caution)]:
        section = {'title': title, 'text': note}
        hits = [m for m in matches if m['side'] == side]
        if hits:
            label = '最佳搭子' if side == 'best' else '最糟搭子'
            hit = hits[0]
            section['match_side'] = side
            section['label'] = ('互为' + label if len(hits) == 2 else
                                f"{data['types'][hit['owner']]['name']}的{label} · {data['types'][hit['code']]['name']}")
        sections.append(section)
    sections.append({'title': '相处建议', 'text': advice})
    return {'sections': sections}

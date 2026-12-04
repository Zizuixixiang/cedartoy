"""FWTI v3 same-generation prototype comparison, from src/logic/compatibility.ts."""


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


# Each axis has a concrete conversation starter and a description of a relative difference.
_AXES = {
    'GD': ('主动联系', '下次由谁发起邀约', '更愿意先开口', '习惯多等一等'),
    'ZR': ('情绪表达', '有分歧时想当场聊还是稍后再谈', '更快表露情绪', '倾向先自己消化'),
    'NL': ('亲密距离', '一周想留几个晚上各自安排', '更想多些陪伴', '更看重个人空间'),
    'YF': ('关系确认', '临时有事时要不要提前说一声', '更在意对方的回应', '比较能放宽心'),
}


def _common_ground(best, va, vb, gaps):
    if not best:
        # An axis can point in the same direction even when the upstream compound flag is inactive.
        for axis in sorted(gaps, key=gaps.get):
            label, _, higher, lower = _AXES[axis]
            if min(va[axis], vb[axis]) >= .3:
                return f'在{label}上，两种原型都{higher}。有这点相似，具体希望对方怎么回应，仍值得聊一聊。'
            if max(va[axis], vb[axis]) <= -.3:
                return f'在{label}上，两种原型都{lower}。可以先从这点相似的习惯谈起。'
        if len(set(gaps.values())) == 1:
            return '四个维度的偏好都有距离。可以先各提一件想一起做的小事，看看有没有都感兴趣的选项。'
        axis = min(gaps, key=gaps.get)
        label, topic, *_ = _AXES[axis]
        return f'两种原型在{label}上的差距相对最小。可以先从「{topic}」找一个双方都能接受的做法。'
    if best == 'alignedCloseness':
        if max(va['NL'], vb['NL']) <= -.3:
            return '两种原型都看重独处。各忙各的也能自在相处，想一个人待会儿时更容易得到理解。'
        if min(va['NL'], vb['NL']) >= .3:
            return '两种原型都喜欢有人陪。想一起吃顿饭或多聊一会儿时，对方也容易理解这份期待。'
        return '两种原型想要的亲密距离相近，商量哪些时间一起过、哪些留给自己时，容易找到交集。'
    if best == 'alignedSecurityThreshold' and min(va['YF'], vb['YF']) > .6:
        return '两种原型都在意关系是否安稳。说出「我想听你确认一下」时，对方也熟悉这种需要。'
    return {
        'lowSharedVigilance': '这组原型整体上对短暂的沉默比较放松。忙起来晚回一条消息，通常还有余地等对方解释。',
        'alignedPacing': '两种原型对谁先联系、多久见一次的期待相近，约下一次见面时容易商量。',
        'alignedExpression': '两种原型表达情绪的节奏接近，有分歧时，比较容易找到彼此都说得下去的时机。',
        'alignedSecurityThreshold': '两种原型需要确认关系的程度接近，比较容易商量什么事值得特意跟对方说一声。',
        'lowVolatility': '这组原型的回应节奏整体较稳定。把一次谈话约到晚一点，往往也能接着聊下去。',
    }[best]


def _friction(worst, codes, data, gaps):
    va, vb = (data['prototypes'][c] for c in codes)
    if worst == 'dualHyperactivation':
        return ('两种原型都对含糊的回应敏感，一句简短的回复可能让双方一起紧张起来。',
                '担心时先问一句「你现在是忙，还是想聊聊刚才的事？」给对方说明的机会。')
    if worst == 'pursueWithdraw':
        return ('一方想尽快靠近，另一方需要退一步；连续追问可能让对方更难回应。',
                '需要缓一缓的人说个方便再聊的时间，想继续聊的人把最想问的一件事留到那时。')
    if worst == 'highVolatility':
        return ('这组原型的回应起伏较大，上一刻谈得顺，下一刻也可能有人想停。',
                '情绪上来时可以先暂停，约好晚些时候由谁重新开口。')

    axis = {'closenessGap': 'NL', 'securityGap': 'YF', 'expressionGap': 'ZR',
            'initiativeGap': 'GD'}.get(worst) or max(gaps, key=gaps.get)
    if worst or gaps[axis] > .4:
        label, topic, higher, lower = _AXES[axis]
        hi, lo = sorted(codes, key=lambda c: data['prototypes'][c][axis], reverse=True)
        return (f"在{label}上，{data['types'][hi]['name']}{higher}，{data['types'][lo]['name']}{lower}。",
                f'可以具体聊聊「{topic}」，各自说一个舒服的安排，再一起试一次。')

    # With similar profiles, a shared habit can still leave a practical question unanswered.
    if max(va['GD'], vb['GD']) <= -.3:
        return ('两边都习惯等对方先开口。即使都想见面，也可能一直没有人提。',
                '这次由一人提个见面时间，下次换另一人发起；想念对方时也可以先发一句问候。')
    if min(va['GD'], vb['GD']) >= .4:
        return ('两边都愿意主动安排，兴致一来，可能各自都定好了不同的计划。',
                '发出邀请时留一个选项，等对方说说想法，再一起定下来。')
    if min(va['ZR'], vb['ZR']) >= .4:
        return ('两边都容易当场表达情绪，说得一急，可能谁也没听完对方那句话。',
                '一次只聊一件事，先让一人说完，再请另一人说说听到了什么。')
    if max(va['ZR'], vb['ZR']) <= -.4:
        return ('两边都偏向把情绪留在心里。一场争执安静下来，有时还有话没说完。',
                '等情绪缓下来，约一个时间各说一句刚才最在意的事。')
    if min(va['NL'], vb['NL']) >= .4:
        return ('两边都喜欢亲近，偶尔有人想独处时，反而可能不好意思开口。',
                '约见面时也给各自留一点空闲，临时想自己待会儿就直接说。')
    if max(va['NL'], vb['NL']) <= -.4:
        return ('两边都珍惜个人空间，忙起来时，想要陪伴的那一刻可能被彼此错过。',
                '各自安排时间之外，也留一个两人都期待的约会；临时想见面就直接提。')
    if max(va['YF'], vb['YF']) <= -.4:
        return ('两边都能放宽心，有时会把沉默当成一切照常，漏掉对方偶尔需要的安慰。',
                '碰到行程有变时顺手报个信，也给对方留一句说说感受的机会。')
    return ('原型对相处节奏的偏好接近，具体到哪天见面、多久回消息，仍可能各有预期。',
            '各举一个最近的例子，说说什么时候想有人陪、什么时候希望晚点再聊。')


def analysis(evaluation, matches, data):
    codes = evaluation['a'], evaluation['b']
    va, vb = (data['prototypes'][c] for c in codes)
    gaps = {axis: abs(va[axis] - vb[axis]) for axis in _AXES}
    active = evaluation['active']
    best = next(iter(active['best']), None)
    worst = next(iter(active['worst']), None)
    caution, advice = _friction(worst, codes, data, gaps)
    sections = []
    for side, title, note in [('best', '合拍之处', _common_ground(best, va, vb, gaps)),
                              ('worst', '需要留意', caution)]:
        section = {'title': title}
        hits = [m for m in matches if m['side'] == side]
        if hits:
            label = '最佳搭子' if side == 'best' else '最糟搭子'
            hit = hits[0]
            section['match_side'] = side
            section['label'] = ('互为' + label if len(hits) == 2 else
                                f"{data['types'][hit['owner']]['name']}的{label} · {data['types'][hit['code']]['name']}")
        if not hits or not active[side]:
            section['text'] = note
        sections.append(section)
    sections.append({'title': '相处建议', 'text': advice})
    return {'credit': '原型与搭子原评来自 Innei，双方原型解读由 CedarToy 补充。', 'sections': sections}

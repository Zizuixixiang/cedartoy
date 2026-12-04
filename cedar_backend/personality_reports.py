"""Owner-facing result sections; the share projection is deliberately much smaller."""

from open_personality_tests import fwti, ipip_big_five, kuma, lbti
from twelve_affection import scoring as twelve
from .personality_tests import summary


def report_view(game, d):
    code = d['result_value']
    view = dict(kind=game, headline=summary(game, d), sections=[])
    sections = view['sections']

    def prose(title, *paragraphs):
        sections.append(dict(title=title, paragraphs=[p for p in paragraphs if p]))

    if game == 'twelve_affection':
        leaders = d['rank_groups'][0]
        name = leaders[0]
        view.update(
            leaders=leaders, secondary=d['secondary'], low_separation=d['low_separation'],
            scores=d['scores'], dimensions={twelve.DIMENSIONS[k]: v for k, v in d['dimensions'].items()},
        )
        prose('这份答卷里的你', *twelve._dimension_notes(d['dimensions']))
        prose(f'{name} · ' + ('示例画像' if len(leaders) > 1 else '基础画像'), *twelve.PROFILES[name].split('\n\n'))
        if d['secondary']:
            sections.append(dict(title='辅人格倾向', entries=[
                dict(name=n, text=twelve.SECONDARY_COPY[n]) for n in d['secondary']
            ]))
        recs = twelve.recommendations(name)
        for key, label in [('best', '最适配'), ('hardest', '最难磨合')]:
            sections.append(dict(title=f'从{name}看 · {label}三系', entries=[
                dict(name=r['type'], score=r['score'], text=r['reason']) for r in recs[key]
            ]))
    elif game == 'lbti':
        t, runner = lbti.TYPES[code], lbti.TYPES[d['secondary']]
        ranking = d['rankings']
        second = ranking[0 if d['fallback'] else 1]['similarity']
        levels = {'L': '低', 'M': '中', 'H': '高'}
        view.update(
            name=t['cn'], caption=code, tagline=t['intro'], fallback=d['fallback'], hybrid=d['hybrid'],
            similarity=d['similarity'], runner=dict(name=runner['cn'], similarity=second),
            dimensions=[dict(label=lbti.DIMS[k]['name'], value=d['scores'][k], level=levels[d['levels'][k]])
                        for k in lbti.ORDER],
            ranking=[dict(label=lbti.TYPES[r['code']]['cn'], value=r['similarity']) for r in ranking[:5]],
            partners=[dict(label=label, names=[lbti.TYPES[c]['cn'] for c in t[key]])
                      for key, label in [('match_high', '天菜'), ('match_low', '毒药')] if t[key]],
        )
        if d['decisive']:
            sections.append(dict(title='关键维度', entries=[
                dict(name=lbti.DIMS[k]['name'] + ' · ' + levels[d['levels'][k]],
                     text={'H': lbti.DIMS[k]['hi'], 'M': '介于两端之间', 'L': lbti.DIMS[k]['lo']}[d['levels'][k]])
                for k in d['decisive']
            ]))
        prose(t['cn'] + '的画像', t['desc'], t['slogan'], t['warning'])
        if d['fallback'] or second >= 55:
            prose(runner['cn'] + '的画像', runner['intro'], runner['desc'], runner['slogan'], runner['warning'])
    elif game == 'fwti':
        t = fwti.TYPES[code]
        hidden = code != d['closest']
        poles = {'避': '回避接触', '追': '主动追求', '闷': '闷在心里', '暴': '当场爆发',
                 '离': '保持距离', '黏': '喜欢黏近', '佛': '放松信任', '疑': '容易起疑'}
        view.update(
            name=t['name'], caption=('隐藏人格 · ' if hidden else '') + code, tagline=t['tagline'],
            closest=fwti.TYPES[d['closest']]['name'] + '（' + d['closest'] + '）' if hidden else None,
            waste_level=t['wasteLevel'], keywords=[word.strip() for word in t['cnSlang'].split('/')],
            axes=[dict(label=name, left=poles[neg], right=poles[pos], value=d['scores'][k])
                  for k, (name, pos, neg) in fwti.DIMS.items()],
            habits=t['traits'], phrases=t['catchphrases'],
            titles=[dict(name=fwti.DATA['titles'][k]['name'], text=fwti.DATA['titles'][k]['description'])
                    for k in d['tags']],
        )
        view['partners'] = []
        for key, label in [('best', '最佳搭子'), ('worst', '最糟搭子')]:
            match = d['matches'][key]
            view['partners'].append(dict(label=label, name=fwti.TYPES[match['code']]['name'],
                                         summary=match['summary'], reasons=match['reasons']))
        view['portrait'] = [t['description']]
        if code == 'ALL':
            view['portrait'].append('你的四维都接近零，在恋爱场上像一面镜子，照见谁就像谁。')
        prose('给你的建议', t['advice'])
        a = d['attachment']
        prose('依恋倾向近似 · ' + a['label'], a['summary'], a['rule'])
    elif game == 'kuma':
        t = kuma.TYPES[code]
        labels = dict(zip('EISNTFJP', ('外向', '内向', '实感', '直觉', '思考', '情感', '计划', '随性')))
        view.update(
            name=t['name'], caption=code, tagline=t['subtitle'],
            axes=[dict(left=labels[a] + ' ' + a, right=labels[b] + ' ' + b,
                       left_score=d['scores'][a], right_score=d['scores'][b],
                       maximum=sum(q['axis'] == a + b for q in kuma.ITEMS) * 2) for a, b in kuma.AXES],
            partners=[dict(name=kuma.TYPES[c]['name'], code=c) for c in t['compatibility']],
            partner_note=t['compatibilityNote'],
        )
        prose('熊型画像', t['description'], t['summary'])
        prose('恋爱风格', t['loveStyle'], t.get('catchphrase'))
        sections.append(dict(title='你的特征', items=t['traits']))
    else:
        view.update(name='五维原分', caption='IPIP', tagline='每维 10 题 · 原分 10～50', headline='大五人格 · 五维原分')
        view['traits'] = [
            dict(label=name, value=d['scores'][k], explanation=explanation)
            for k, (name, explanation) in ipip_big_five.DIMENSIONS.items()
        ]
    return view

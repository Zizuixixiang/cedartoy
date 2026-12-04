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

    def listing(title, items, *, detail=False):
        if items:
            sections.append(dict(title=title, items=list(items), detail=detail))

    def metrics(title, rows, lower, upper):
        sections.append(dict(
            title=title, detail=True,
            bars=[dict(label=name, value=value, min=lower, max=upper) for name, value in rows],
        ))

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
        view.update(name=t['cn'], caption=code, tagline=t['intro'])
        prose('', t['desc'], t['slogan'], t['warning'])
        place = '最接近的标准型' if d['fallback'] else '双型' if d['hybrid'] else '次匹配'
        similarity = d['rankings'][0 if d['fallback'] else 1]['similarity']
        runner_copy = (runner['intro'], runner['desc'], runner['slogan'], runner['warning'])
        sections.append(dict(title=place, entries=[dict(
            name=runner['cn'], value=f'{similarity}%', paragraphs=runner_copy if d['fallback'] or similarity >= 55 else (),
        )]))
        listing('关键维度', [
            lbti.DIMS[k]['name'] + ' · '
            + {'H': lbti.DIMS[k]['hi'], 'M': '介于两端之间', 'L': lbti.DIMS[k]['lo']}[d['levels'][k]]
            for k in d['decisive']
        ])
        for label, key in [('天菜', 'match_high'), ('毒药', 'match_low')]:
            if t[key]:
                prose(label, '、'.join(lbti.TYPES[c]['cn'] for c in t[key]))
        listing('相似度前五', [f"{lbti.TYPES[r['code']]['cn']} · {r['similarity']}%" for r in d['rankings'][:5]], detail=True)
        metrics('十维得分', [(lbti.DIMS[k]['name'] + ' · ' + d['levels'][k], v) for k, v in d['scores'].items()], 2, 8)
    elif game == 'fwti':
        t = fwti.TYPES[code]
        hidden = code != d['closest']
        view.update(name=t['name'], caption=('隐藏人格 · ' if hidden else '') + code, tagline=t['tagline'])
        view['meta'] = f"恋爱废物指数 · {t['wasteLevel']}　关键词 · {t['cnSlang']}"
        prose('', t['description'])
        if hidden:
            prose('最接近的主型', f"{fwti.TYPES[d['closest']]['name']}（{d['closest']}）")
        if code == 'ALL':
            prose('', '你的四维都接近零，在恋爱场上像一面镜子，照见谁就像谁。')
        if d['tags']:
            sections.append(dict(title='附加称号', entries=[
                dict(name=fwti.DATA['titles'][k]['name'], text=fwti.DATA['titles'][k]['description']) for k in d['tags']
            ]))
        listing('你的日常', t['traits'])
        listing('口头禅', t['catchphrases'])
        prose('给你的建议', t['advice'])
        a = d['attachment']
        prose('依恋倾向近似 · ' + a['label'], a['summary'], a['rule'])
        for key, label in [('best', '最佳搭子'), ('worst', '最糟搭子')]:
            m = d['matches'][key]
            prose(label + ' · ' + fwti.TYPES[m['code']]['name'], m['summary'], *m['reasons'])
        metrics(
            '四维倾向（−1～1）',
            [(f"{fwti.DIMS[k][0]} · {fwti.DIMS[k][2]}／{fwti.DIMS[k][1]}", v) for k, v in d['scores'].items()], -1, 1,
        )
        listing('你的答题片段', [
            f"{c['question']}　你选了「{c['answer']}」（{c['score']:+d}）。" for c in d['evidence']
        ], detail=True)
    elif game == 'kuma':
        t = kuma.TYPES[code]
        view.update(name=t['name'], caption=code, tagline=t['subtitle'])
        prose('', t['description'], t['summary'])
        prose('恋爱风格', t['loveStyle'], t.get('catchphrase'))
        listing('你的特征', t['traits'])
        prose('合拍的类型', '、'.join(kuma.TYPES[c]['name'] + ' ' + c for c in t['compatibility']), t['compatibilityNote'])
        listing('四轴得分', [f"{a} {d['scores'][a]} ／ {b} {d['scores'][b]}" for a, b in kuma.AXES], detail=True)
    else:
        view.update(name='五维原分', caption='IPIP', tagline='每维 10 题 · 原分 10～50', headline='大五人格 · 五维原分')
        view['traits'] = [
            dict(label=name, value=d['scores'][k], explanation=explanation)
            for k, (name, explanation) in ipip_big_five.DIMENSIONS.items()
        ]
    return view

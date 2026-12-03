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

    def listing(title, items):
        if items:
            sections.append(dict(title=title, items=list(items)))

    def metrics(title, rows, lower, upper, radar=False):
        sections.append(
            dict(
                title=title,
                radar=radar,
                bars=[dict(label=name, value=value, min=lower, max=upper) for name, value in rows],
            )
        )

    if game == 'twelve_affection':
        name = d['ranking'][0]
        example = len(d['rank_groups'][0]) > 1
        metrics('十二系独立匹配分 · 0～100', d['scores'].items(), 0, 100, radar=True)
        prose(f'{name} · ' + ('示例画像' if example else '基础画像'), *twelve.PROFILES[name].split('\n\n'))
        listing('这份答卷里的你', twelve._dimension_notes(d['dimensions']))
        listing(
            '辅人格倾向', [f'{n}（{d["scores"][n]:g}） · {twelve.SECONDARY_COPY[n]}' for n in d['secondary']]
        )
        metrics('十二维倾向', [(twelve.DIMENSIONS[k], v) for k, v in d['dimensions'].items()], 0, 1)
        recs = twelve.recommendations(name)
        for key, label in [('best', '最适配'), ('hardest', '最难磨合')]:
            listing(
                f'从{name}看 · {label}三系',
                [f'{r["type"]} · {r["score"]} 分　{r["reason"]}' for r in recs[key]],
            )
    elif game == 'lbti':
        t, runner = lbti.TYPES[code], lbti.TYPES[d['secondary']]
        prose(t['intro'], t['desc'], t['slogan'], t['warning'])
        place = '最接近的标准型' if d['fallback'] else '双型' if d['hybrid'] else '次匹配'
        if d['fallback'] or d['rankings'][1]['similarity'] >= 55:
            prose(
                place + ' · ' + runner['cn'],
                runner['intro'],
                runner['desc'],
                runner['slogan'],
                runner['warning'],
            )
        listing(
            '相似度前五', [f"{lbti.TYPES[r['code']]['cn']} · {r['similarity']}%" for r in d['rankings'][:5]]
        )
        for label, key in [('天菜', 'match_high'), ('毒药', 'match_low')]:
            listing(label, [lbti.TYPES[c]['cn'] for c in t[key]])
        listing(
            '关键维度',
            [
                lbti.DIMS[k]['name']
                + ' · '
                + {'H': lbti.DIMS[k]['hi'], 'M': '介于两端之间', 'L': lbti.DIMS[k]['lo']}[d['levels'][k]]
                for k in d['decisive']
            ],
        )
        metrics(
            '十维得分',
            [(lbti.DIMS[k]['name'] + ' · ' + d['levels'][k], v) for k, v in d['scores'].items()],
            2,
            8,
        )
    elif game == 'fwti':
        t = fwti.TYPES[code]
        prose(t['tagline'], f"恋爱废物指数 · {t['wasteLevel']}　关键词 · {t['cnSlang']}", t['description'])
        if code != d['closest']:
            prose('隐藏人格', f"最接近的主型 · {fwti.TYPES[d['closest']]['name']}（{d['closest']}）")
        listing('你的日常', t['traits'])
        listing('口头禅', t['catchphrases'])
        prose('给你的建议', t['advice'])
        metrics(
            '四维倾向',
            [('／'.join(fwti.DIMS[k][1:]) + ' · ' + fwti.DIMS[k][0], v) for k, v in d['scores'].items()],
            -1,
            1,
        )
        listing(
            '你的答题片段',
            [f"{c['question']}　你选了「{c['answer']}」（{c['score']:+d}）。" for c in d['evidence']],
        )
        a = d['attachment']
        prose('依恋倾向近似 · ' + a['label'], a['rule'], a['summary'])
        listing(
            '附加称号',
            [
                fwti.DATA['titles'][k]['name'] + ' · ' + fwti.DATA['titles'][k]['description']
                for k in d['tags']
            ],
        )
        for key, label in [('best', '最佳搭子'), ('worst', '最糟搭子')]:
            m = d['matches'][key]
            prose(label + ' · ' + fwti.TYPES[m['code']]['name'], m['summary'], *m['reasons'])
    elif game == 'kuma':
        t = kuma.TYPES[code]
        prose(t['subtitle'], t['description'], t['summary'])
        prose('恋爱风格', t['loveStyle'], t.get('catchphrase'))
        listing('你的特征', t['traits'])
        listing('四轴得分', [f"{a} {d['scores'][a]} ／ {b} {d['scores'][b]}" for a, b in kuma.AXES])
        prose(
            '合拍的类型',
            '、'.join(kuma.TYPES[c]['name'] + ' ' + c for c in t['compatibility']),
            t['compatibilityNote'],
        )
    else:
        view['headline'] = '大五人格 · 五维原分'
        metrics(
            '每维 10 题 · 原分 10～50',
            [(name, d['scores'][k]) for k, (name, _) in ipip_big_five.DIMENSIONS.items()],
            10,
            50,
        )
        for name, explanation in ipip_big_five.DIMENSIONS.values():
            prose(name, explanation)
    return view

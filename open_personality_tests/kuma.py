"""Chinese translation of the public Kuma Type Shindan questionnaire and reports."""
from .common import load_data, options

TITLE = 'Kuma 恋爱人格'
SOURCE = dict(author='Kuma Type Shindan Data contributors', license='MIT（计分代码及整理的数据）',
              version='33c131f1db123ab66bf6ea5b59c218d0ca49ae78',
              url='https://github.com/kumatype-shindan/kuma-type-data')
PROMPT = '请按自己或人设在恋爱中的想法作答。这是以恋爱场景为主题的娱乐测试。'
DATA = load_data('kuma')
TYPES = DATA['types']
OPTIONS = options(['很不符合', '比较不符合', '中立', '比较符合', '很符合'], -2)
ITEMS = [{**q, 'options': OPTIONS} for q in DATA['questions']]
AXES = ('EI', 'SN', 'TF', 'JP')
GROUPS = ('logic', 'passion', 'natural', 'steady')
AFFINITY = ((8, 12, 6, 10), (12, 9, 11, 8), (6, 11, 9, 10), (10, 8, 10, 9))


def score(questions, answers):
    poles = dict.fromkeys('EISNTFJP', 0)
    for q, v in zip(questions, answers):
        positive = q['positive']
        pole = positive if v >= 0 else q['axis'].replace(positive, '')
        poles[pole] += abs(v)
    code = ''.join(a if poles[a] > poles[b] else b for a, b in AXES)
    return {'result_value': code, 'scores': poles}


def report(result):
    code = result['result_value']
    t = TYPES[code]
    return '\n'.join([f"{TITLE} · {t['name']}（{code}）", t['subtitle'], t['description'],
                      t['summary'], t['loveStyle'], *([t['catchphrase']] if 'catchphrase' in t else []),
                      *['· ' + s for s in t['traits']],
                      '合拍的类型 · ' + '、'.join(TYPES[c]['name'] + ' ' + c for c in t['compatibility']),
                      t['compatibilityNote']])


def pair(a, b):
    a, b = a.upper(), b.upper()
    me, you = TYPES[a], TYPES[b]
    hit = (b in me['compatibility'], a in you['compatibility'])
    same = me['group'] == you['group']
    bonus = 8 if same else AFFINITY[GROUPS.index(me['group'])][GROUPS.index(you['group'])]
    value = min(96, 62 + (22 if all(hit) else 16 if any(hit) else 0) + bonus)
    if a == b:
        headline = f"两只{me['name']}在一起"
        good = [me['loveStyle']]
        watch = ['被催着回应时，你们都可能说不出真心话。给彼此一点时间，再各自说说希望对方怎样表达爱。']
    else:
        names = f"{me['name']}和{you['name']}"
        headline = names + ('很容易自然而然地互相吸引。' if any(hit) else '越能欣赏彼此的不同，感情越深。')
        good = [f"{t['name']} · {t['loveStyle']}" for t in (me, you)]
        watch = [f"{me['name']}是「{me['subtitle']}」，被催促时可能很难讲出真心话。",
                 f"{you['name']}是「{you['subtitle']}」，提前说说希望怎样表达爱，相处起来更安稳。"]
    good.append('看重的恋爱节奏相近，容易建立安全感。' if same else '各有所长，分工时能互相补足。')
    return dict(a=a, b=b, score=value, direct=any(hit), mutual=all(hit),
                level='格外合拍' if value >= 88 else '相处相当舒服' if value >= 78 else '慢慢培养默契',
                headline=headline, goodPoints=good, watchPoints=watch,
                advice=['商量好等对方回应的时间，少一点试探，多一点确认。',
                        '用简短的话告诉对方，你喜欢对方哪里。', '心里不安时先缓一缓，约好下次见面或聊天的时间。'])


def pair_report(p):
    return '\n'.join([f"{p['level']} · {p['score']} 分", p['headline'],
                      '合拍之处', *p['goodPoints'], '相处时留意', *p['watchPoints'], '建议', *p['advice']])

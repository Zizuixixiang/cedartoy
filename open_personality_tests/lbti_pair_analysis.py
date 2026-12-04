"""CedarToy's short comparison of answer dimensions, independent of LBTI's type lists."""
from dataclasses import dataclass

from .lbti import ORDER, TYPES


@dataclass(frozen=True)
class Topic:
    low: str
    high: str
    question: str
    practice: str


# In a tie, favour a concrete repair or everyday decision.
TOPICS = {
    'C1': Topic('愿意在争执后先开口', '习惯在争执后等对方先开口',
                '争执后多久再开口', '需要静一静时，先约好几点回来谈。提出暂停的人到点先开口。'),
    'M1': Topic('享受熟悉的约会安排', '喜欢给约会换点新花样',
                '周末要不要换个新去处', '下次约会各提一个去处，再一起挑。也可以去熟悉的街区试一家新店。'),
    'C2': Topic('习惯先把不快放在心里', '愿意把不快说出来谈',
                '什么时候谈心里的不快', '挑一件还放不下的小事，先问对方现在方便听，还是饭后再聊。'),
    'B2': Topic('愿意给彼此的社交留出空间', '容易在意对方和谁来往',
                '和朋友单独见面时想知道哪些事', '有介意的邀约就说清在担心什么。手机里的消息由本人决定是否分享。'),
    'A1': Topic('遇到晚回消息也比较安心', '容易因迟迟收不到回复而不安',
                '忙起来时怎样保持联系', '忙之前留一句“大约晚饭后回你”，等消息的人也可以直接说想几点联系。'),
    'A2': Topic('乐于让对方靠近自己的生活', '在亲密关系推进时想留些距离',
                '临时见面或留宿要提前多久商量', '留宿前先问今晚方便吗，等对方答应再出门。想独处时可以另约见面时间。'),
    'E3': Topic('对纪念日的排场看得较淡', '喜欢为纪念日专门做些准备',
                '纪念日要怎么过', '下个纪念日前各说一件期待的小事，再商量普通晚餐还是特别安排。'),
    'B1': Topic('喜欢把两个人的日程排在一起', '喜欢给自己的活动留出时间',
                '一周留多少时间各自安排', '一起看下周的日历，先圈出想见面的晚上，其余时间各自安排。'),
    'M3': Topic('更愿意先过好眼下的日子', '喜欢提前商量两个人的将来',
                '想把将来的事谈到哪一步', '谈见家人或同住前，先说清这次只是聊想法，还是要一起定日期。'),
    'E1': Topic('习惯等对方先发出邀请', '愿意主动约对方见面',
                '下一次由谁发出邀请', '想见面的人先提一个具体时间，给对方留出答应、改期或婉拒的空间。'),
}

# Sharing one of these directions can amplify friction.
RISKS = {
    ('C1', 1): '一次争执可能就这样拖上几天',
    ('A1', 1): '一段消息空白可能让两边都反复猜测',
    ('A2', 1): '一谈到同住，两边都可能退开，却没说想留多少空间',
    ('B2', 1): '一次朋友聚餐可能变成彼此查问行程',
    ('C2', -1): '同一件事可能让两边都介意，却一直没人提起',
    ('E1', -1): '即使都想见面，邀约也容易一直搁着',
}

LEVELS = {'L': -1, 'M': 0, 'H': 1}


def _profile(code, detail):
    """Use measured distance from the midpoint, or only direction when that is all we have."""
    detail = detail if isinstance(detail, dict) else {}
    scores, levels = detail.get('scores'), detail.get('levels')
    measured = {}
    numeric = set()
    for dim in ORDER:
        score = scores.get(dim) if isinstance(scores, dict) else None
        level = levels.get(dim) if isinstance(levels, dict) else None
        if type(score) is int and 2 <= score <= 8:
            measured[dim] = score - 5
            numeric.add(dim)
        elif isinstance(level, str) and level in LEVELS:
            measured[dim] = LEVELS[level]
    if measured:
        source = '答卷十维得分' if len(numeric) == len(ORDER) else '留存的答卷维度'
        return measured, numeric, source
    # The fallback type means no standard prototype fitted. Its placeholder Ms are not observations.
    if code == 'SCHRODINGER':
        return {}, set(), '历史成绩缺少可用维度'
    pattern = TYPES[code]['pattern'].replace('-', '')
    return dict(zip(ORDER, (LEVELS[mark] for mark in pattern))), set(), '类型原型（缺少答卷维度）'


def _direction(value):
    return (value > 0) - (value < 0)


def _preference(topic, value):
    return topic.high if value > 0 else topic.low


def analyze(pair, detail_a, detail_b):
    a, numeric_a, source_a = _profile(pair['a'], detail_a)
    b, numeric_b, source_b = _profile(pair['b'], detail_b)
    basis = '双方' + source_a if source_a == source_b else f'你 · {source_a} / 对方 · {source_b}'
    result = dict(basis=basis)
    if '原表未列出' in (pair['a_to_b'], pair['b_to_a']):
        result['table_note'] = '原表只列天菜和毒药，未列出的方向也可能合拍。'

    dims = [d for d in TOPICS if d in a and d in b]
    if not dims:
        # No common evidence, including old fallback results. Give a conversation prompt only.
        return dict(result, fit='缺少双方可对照的维度，可以先聊聊各自喜欢怎样过周末。',
                    friction='现有记录无法判断你们在见面频率上是否有分歧。',
                    advice='各自在下周的日历上圈出想见面的晚上，看哪些时间重合，再约一次。')

    # A stored level or prototype gives a direction, never a strength within that band.
    for dim in dims:
        if dim not in numeric_a or dim not in numeric_b:
            a[dim], b[dim] = _direction(a[dim]), _direction(b[dim])

    def shared_risk(d):
        if a[d] * b[d] > 0:
            return RISKS.get((d, _direction(a[d])))

    def common_strength(d):
        return min(abs(a[d]), abs(b[d])), -abs(a[d] - b[d])

    def friction_priority(d):
        if shared_risk(d):
            return 2 * min(abs(a[d]), abs(b[d])), 1
        if _direction(a[d]) != _direction(b[d]):
            return abs(a[d] - b[d]), 0
        if abs(a[d] - b[d]) >= 2:
            return 1, -1  # A within-band difference comes after an opposed or shared-risk direction.
        return 0, 0

    shared = [d for d in dims if a[d] * b[d] > 0 and not shared_risk(d)]
    fit = max(shared, key=common_strength) if shared else None
    watch = max((d for d in dims if d != fit), key=friction_priority, default=fit)
    topic = TOPICS[watch]
    left, right = a[watch], b[watch]

    if fit:
        result['fit'] = '你们都' + _preference(TOPICS[fit], a[fit]) + '。'
    else:
        # A neutral response, an opposing direction or a shared risk is not a positive match.
        entry = next((d for d in dims if d != watch and a[d] == b[d] == 0), None)
        if entry:
            result['fit'] = f'关于{TOPICS[entry].question}，双方都没有明显偏向，可以留到当次一起决定。'
        else:
            result['fit'] = '从现有维度还看不出能让相处更轻松的共同倾向。'
            other = next((d for d in dims if d != watch), None)
            if other:
                result['fit'] += f'可以先从“{TOPICS[other].question}”找找交集。'

    risk = shared_risk(watch)
    if risk:
        result['friction'] = f'你们都{_preference(topic, left)}，{risk}。'
    elif _direction(left) != _direction(right):
        if left and right:
            result['friction'] = f'你{_preference(topic, left)}，对方{_preference(topic, right)}。'
        else:
            who, other = ('你', '对方') if left else ('对方', '你')
            result['friction'] = f'{who}{_preference(topic, left or right)}，{other}在这一点上没有明显偏向。'
    elif abs(left - right) >= 2:
        who = '你' if abs(left) > abs(right) else '对方'
        shared = f'你们都{_preference(topic, left)}，' if fit != watch else ''
        result['friction'] = f'{shared}{who}的倾向更明显。可以聊聊“{topic.question}”。'
    else:
        result['friction'] = f'暂时看不出明显分歧，可以具体核对“{topic.question}”。'
    result['advice'] = topic.practice
    return result


def format_analysis(analysis):
    lines = [analysis['table_note']] if 'table_note' in analysis else []
    lines.extend([f"相处分析 · {analysis['basis']}",
                  '相处契合点 · ' + analysis['fit'], '需要磨合的地方 · ' + analysis['friction'],
                  '相处建议 · ' + analysis['advice']])
    return '\n'.join(lines)

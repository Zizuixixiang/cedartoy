"""Read two authorized LBTI reports. Only observed scores and levels enter the chart."""
from dataclasses import dataclass

from .lbti import DIMS, ORDER, TYPES


@dataclass(frozen=True)
class Topic:
    low: str
    high: str
    # A possible benefit at each pole. Empty when sharing that pole can compound a risk.
    fit_low: str
    fit_high: str
    opening: str  # A possible meeting point when preferences differ or are undecided.
    tension: str
    practice: str


TOPICS = {
    'C1': Topic(
        '愿意在争执后先开口', '习惯在争执后等对方先开口',
        '两个人都有可能迈出和好的第一步。一场口角过后，即使谁也没想好该怎么解释，至少还有机会坐回同一张桌子。',
        '',
        '争执过后可以先恢复一点日常联系。愿意接一杯水、坐一会儿，也可以是重新开口的起点。',
        '先来敲门的人可能只是想知道还能不能谈，关上门的人却可能以为一开口就得把整件事说清楚。',
        '需要静一静时，先约好几点回来谈。提出暂停的人可以说「我想自己走一圈，八点我来找你」。到了约好的时间，哪怕还没消气，也先回一句现在能谈到哪里。'),
    'M1': Topic(
        '享受熟悉的约会安排', '喜欢给约会换点新花样',
        '一起回常去的店，聊聊这周遇见的人，也能像一次认真赴约。临时想见面时，也比较容易挑到一个都乐意去的地方。',
        '一次偶然路过的小展，可能两个人都愿意为它改道。轮流发现新去处，约会的兴致就有机会从两边接续下去。',
        '可以从两人都方便到的街区出发，保留最喜欢的那家店，也留一点时间走一条没走过的路。',
        '再去老地方，有人看重的是那里的自在，也有人惦记最近很少有新鲜事。一句「又去那里」容易被听成嫌相处无聊。',
        '下次约会先各挑一个地方，说说想重温什么、又想试点什么。可以照旧在街角吃饭，饭后请想换口味的人挑一条散步的路线，走到觉得尽兴再回家。'),
    'C2': Topic(
        '习惯先把不快放在心里', '愿意把不快说出来谈',
        '',
        '哪句话让人不舒服，有机会在话题过去以前说清。两个人都愿意接着谈，澄清误会就不必全靠一方追问。',
        '可以从一句具体的话谈起。先确认当时听出了什么意思，两个人就有机会在同一件事上接着聊。',
        '一句「没事」有时只是还没理好思绪。话题就此翻过去，介意的细节可能在下次遇到相似情形时一起冒出来。',
        '重新聊起那件事时，先挑一句还放不下的话，说出自己当时怎么理解。听的人先用自己的话复述一句，等对方确认听对了，再解释当时为什么那么说。'),
    'B2': Topic(
        '愿意给彼此的社交留出空间', '容易在意对方和谁来往',
        '和老朋友单独吃顿饭，通常不必预先想一长串解释。回家后愿意讲起饭桌上的趣事，这份分享也就少了一层交差的意味。',
        '',
        '可以把和朋友见面当成一次小约定，先说哪些变化会影响共同安排，再决定哪些趣事回来慢慢讲。',
        '聊聚餐时，一句「还有谁」可能是在找安心，也可能被听成盘问。问得越细，原本想分享的那个人反而越难开口。',
        '遇到让人在意的邀约，先说是哪件事勾起了担心，再约定哪些行程变化需要知会。聊天记录和朋友的私事留给本人决定。若还不放心，把问题落在这次邀约上聊。'),
    'A1': Topic(
        '遇到晚回消息也比较安心', '容易因迟迟收不到回复而不安',
        '各自忙起来的时候，聊天可以自然停一阵。忙完再接着讲上午没说完的笑话，也比较容易回到原来的亲近里。',
        '',
        '回复快慢有商量的余地。把确实要等答复的事说清楚，普通闲聊就可以留到都有空的时候。',
        '工作拖晚的那一两个小时，发消息的人看不到对面正在忙什么。追问和简短的回话碰在一起，很容易让等待变得更难受。',
        '忙之前留一句「晚上吃完饭给你电话」。等消息的人也可以直接说最想确认的事，到点还走不开就补一句新的时间，让对面知道今晚还要不要等。'),
    'A2': Topic(
        '乐于让对方靠近自己的生活', '在关系推进时想留些距离',
        '买菜、做饭这些寻常事也可能是两人都欢迎的陪伴。关系往前走一步时，比较容易找到一件都愿意一起试做的小事。',
        '',
        '关系可以从一次短短的来访往前走。见面有个说得清的起止，答应邀请时就更容易照顾自己的节奏。',
        '一方顺口说出「要不要留下来」，另一方可能已经在想同住以后还有多少自己的空间，眼前的一次留宿就变重了。',
        '谈同住前可以先试一个周末。提前说好哪段时间一起做饭、哪段各自休息，结束后各说一个希望保留的细节、一处想调整的地方，再决定要不要延长。'),
    'E3': Topic(
        '对纪念日的排场看得较淡', '喜欢为纪念日专门做些准备',
        '日子过得简简单单，也容易被彼此当成用心的选择。碰上忙碌的一周，一顿家常饭就有机会成为两个人都满意的庆祝。',
        '提前留出一个晚上、记得对方提过的小心愿，都容易得到回应。准备时的期待也可以从一个人的心事变成两人的乐趣。',
        '庆祝可以从一件都喜欢的小事开始。即使对礼物的期待不同，也可以给这一天留下一段共同记得的时间。',
        '同一顿晚餐，有人记得的是两个人都准时赴约，有人还等着一句特意的祝福。心里给这一天留的位置未必一样。',
        '节日前各说一件最想保留的小事，比如写张卡片或一起做晚饭。先把那一件放进日历，再决定还有没有余力准备惊喜。如果当天要加班，也给这件小事另留一个晚上。'),
    'B1': Topic(
        '喜欢把两个人的日程排在一起', '喜欢给自己的活动留出时间',
        '平时要做的事也能成为碰面的理由。一起买菜或者顺路回家，两个人都比较容易把这段寻常的时间算作陪伴。',
        '周末各有半天做自己的事，重逢时反倒多了些故事可以讲。提前约好一起吃晚饭，白天的安排就容易各自做主。',
        '可以先找出都想保留的一顿饭。只定这一段，也给两个人留下了商量饭前饭后怎么过的余地。',
        '只约了周六吃饭，有人可能把饭后也空出来，另一方已经约了朋友。到结账才对日程，散场就容易被理解为扫兴。',
        '排下周日历时，先圈出两个人都想见面的那一晚，同时说清饭后是否另有安排。想多待一会儿，可以当面另约一个空档，像「这周六我得先走，下周日我们要不要一起吃早饭」。'),
    'M3': Topic(
        '更愿意先过好眼下的日子', '喜欢提前商量两个人的将来',
        '今天聊得高兴，就可以先把这次相聚过好。要不要把彼此放进更远的安排，两个人比较容易给那个答案留一点时间。',
        '一起想象明年在哪里过节，可能本身就是亲近的时刻。双方都有兴趣把未来谈具体，一项打算也比较容易有人接着商量。',
        '聊将来可以从最近的一桩安排开始。一起看看下个月有没有空，比当场答应遥远的打算更容易找到落点。',
        '随口提到过年一起回家，有人只是在试探想法，有人却已经听出了承诺。后来迟迟没定日期，就可能被当作反悔。',
        '聊见家人之前，先问这次是交换想法，还是要敲定日期。暂时拿不准的一方可以约个再聊的日子，比如等排班出来再一起看车票，让对方知道哪件事还需要时间。'),
    'E1': Topic(
        '习惯等对方先发出邀请', '愿意主动约对方见面',
        '',
        '看到想去的地方，两边都有人愿意开口。即使第一次时间碰不上，下一次邀约也有机会从另一边发起，心意容易被看见。',
        '邀约和回应都能传达心意。有人先发来时间，另一个人接过来挑个地方，这顿饭就有了两个人的主意。',
        '谁先开口很容易被当作谁更上心。连续几次由同一个人提见面，即使每次都聊得愉快，也可能留下一个没问出的疑问。',
        '下次告别前，想再见的人可以先提一个时间。收到邀请的人即使那天没空，可以另提一个可行的日子，顺带说说想去哪里。约的人听见一个具体打算，就知道自己的心意有了回应。'),
}

RISKS = {
    ('C1', 1): '一次争执可能就这样拖上几天。哪怕已经消了气，谁先打破安静也可能被当成谁要先认错',
    ('A1', 1): '一段消息空白可能让两边都反复猜测。为了确认彼此还在意而追发几条，拿起手机的人也容易感到自己回得太迟',
    ('A2', 1): '一谈到同住，两边都可能退开，却没说想留多少空间。话题虽过去了，谁还愿意再靠近一步，反倒更难从沉默里听出来',
    ('B2', 1): '一次朋友聚餐可能变成彼此查问行程。为了让对方安心而交代得越来越细，下次漏说一件小事也可能引起猜疑',
    ('C2', -1): '同一件事可能让两边都介意，却一直没人提起。表面已经恢复如常，下一次相似的玩笑却可能把上回没讲完的不快又勾起来',
    ('E1', -1): '即使都想见面，邀约也容易一直搁着。彼此都怕临时开口会打扰，最后两人的日历上都给别的事情留出了时间',
}
# Prefer two facets of the same moment when the evidence is otherwise as strong.
SCENES = [('C1', 'C2'), ('M1', 'E3'), ('A1', 'B2'), ('A2', 'B1'), ('M3', 'E1')]
RISK_PRACTICES = {
    'C1': '如果两边都不想先低头，可以在心情好的时候约一句暗号，比如「晚饭后坐一会儿」。谁先发都只表示愿意重开话题，事情的对错留到坐下来再谈。',
    'C2': '两个人都习惯把不快收起来，可以在散步时各挑一件小事，从「那天我其实有点介意」说起。一次只谈这一件，说到谁需要歇口气就停一停。',
    'B2': '下次各自赴约前，先商量好只说跟共同安排有关的事，比如几点回来吃晚饭。谁心里不踏实就说在担心什么，把朋友的私聊和手机密码留在谈话之外。',
    'A1': '两个人都等过消息的话，可以各讲一次最难熬的是哪段空白。试着只给需要回复的消息加一句「今天想听听你的想法」，忙完再把这条接起来。',
    'A2': '提起同住时，先各说一件即使住在一起也想自己做的事，再挑一次短短的留宿试试。第二天分别说说最自在和最想独处的时刻，再聊下一次。',
    'E1': '都在等邀请时，可以把下次见面的第一步拆小。这回一个人发想去的店，另一个人挑时间。吃完饭时交换分工，让「我也想见你」有个说出口的机会。',
}
LEVELS = {'L': '低', 'M': '中', 'H': '高'}


def _observed(detail):
    detail = detail if isinstance(detail, dict) else {}
    scores, levels = detail.get('scores'), detail.get('levels')
    observed = {}
    for dim in ORDER:
        score = scores.get(dim) if isinstance(scores, dict) else None
        level = levels.get(dim) if isinstance(levels, dict) else None
        if type(score) is int and 2 <= score <= 8:
            observed[dim] = score
        elif isinstance(level, str) and level in LEVELS:
            observed[dim] = LEVELS[level]
    return observed


def _profile(code, observed):
    if observed:
        complete = len(observed) == len(ORDER) and all(type(v) is int for v in observed.values())
        return observed, '答卷十维得分' if complete else '留存的答卷维度'
    if code == 'SCHRODINGER':
        return {}, '历史成绩缺少可用维度'
    pattern = TYPES[code]['pattern'].replace('-', '')
    return dict(zip(ORDER, (LEVELS[v] for v in pattern))), '类型原型（缺少答卷维度）'


def _offset(value):
    if type(value) is int:
        return value - 5
    return {'低': -1, '中': 0, '高': 1}[value]


def _sign(value):
    return (value > 0) - (value < 0)


@dataclass(frozen=True)
class Comparison:
    dim: str
    a: int
    b: int

    @classmethod
    def from_values(cls, dim, left, right):
        a, b = _offset(left), _offset(right)
        if type(left) is not int or type(right) is not int:
            # Band-only evidence cannot establish distance within or between bands.
            a, b = _sign(a), _sign(b)
        return cls(dim, a, b)

    @property
    def topic(self):
        return TOPICS[self.dim]

    @property
    def risk(self):
        return RISKS.get((self.dim, _sign(self.a))) if self.a * self.b > 0 else None

    def fit_priority(self):
        if self.risk:
            return (0, 0)
        if self.a * self.b > 0:
            return (3, min(abs(self.a), abs(self.b)))
        return (2 if self.a == self.b else 1, -abs(self.a - self.b))

    def friction_priority(self):
        if self.risk:
            return (2 * min(abs(self.a), abs(self.b)), 1)
        return (abs(self.a - self.b), 0)

    def preference(self, value):
        if value == 0:
            return f'在{DIMS[self.dim]["name"]}上没有明显偏向'
        return self.topic.high if value > 0 else self.topic.low

    def contrast(self):
        if _sign(self.a) == _sign(self.b):
            shared = '你们都' + self.preference(self.a)
            if abs(self.a - self.b) >= 2:
                who = '你' if abs(self.a) > abs(self.b) else '对方'
                shared += f'，{who}的倾向更明显'
            return shared
        return f'你{self.preference(self.a)}，对方{self.preference(self.b)}'

    def fit_text(self):
        if self.risk:
            return self.topic.opening
        if self.a * self.b > 0:
            benefit = self.topic.fit_high if self.a > 0 else self.topic.fit_low
            return self.contrast() + '。' + benefit
        return self.contrast() + '。' + self.topic.opening

    def friction_text(self):
        if self.risk:
            return self.contrast() + '，' + self.risk + '。'
        if self.a != self.b:
            return self.contrast() + '。' + self.topic.tension
        return f'在{DIMS[self.dim]["name"]}上，你们的倾向相近。' + self.topic.tension


def _choose(comparisons, priority):
    first = max(comparisons, key=priority)
    related = next(scene for scene in SCENES if first.dim in scene)
    rest = [item for item in comparisons if item != first]
    if not rest:
        return [first]
    second = max(rest, key=lambda item: (priority(item), item.dim in related))
    return [first, second]


def analyze(pair, detail_a, detail_b):
    left, right = _observed(detail_a), _observed(detail_b)
    dimensions = [dict(name=DIMS[d]['name'], a=left.get(d), b=right.get(d)) for d in ORDER]
    a, source_a = _profile(pair['a'], left)
    b, source_b = _profile(pair['b'], right)
    basis = '双方' + source_a if source_a == source_b else f'你 · {source_a} / 对方 · {source_b}'
    result = dict(dimensions=dimensions, basis=basis)
    comparable = [Comparison.from_values(d, a[d], b[d]) for d in TOPICS if d in a and d in b]
    if not comparable and left and right and 'SCHRODINGER' not in (pair['a'], pair['b']):
        # Disjoint historical observations can still be shown individually in the chart.
        a, _ = _profile(pair['a'], {})
        b, _ = _profile(pair['b'], {})
        comparable = [Comparison.from_values(d, a[d], b[d]) for d in TOPICS]
        result['basis'] = '双方类型原型（留存的答卷维度没有重合）'
    if not comparable:
        basis_note = '缺少双方可对照的维度。'
        for who, profile, source in (('你', a, source_a), ('对方', b, source_b)):
            if profile:
                dim = next(d for d in TOPICS if d in profile)
                item = Comparison.from_values(dim, profile[dim], profile[dim])
                origin = '类型原型' if source.startswith('类型原型') else '留存维度'
                basis_note += f'按{who}的{origin}，{who}{item.preference(item.a)}。'
        return dict(result, fit=basis_note + '现有记录不足以判断哪些习惯合得来。',
                    friction='单凭这次留下的类型名称，无法判断哪一方更想见面，或谁会在争执后先开口。',
                    advice='可以拿最近一次改约聊聊。各自说说当时最在意的是换个时间，还是先听到一句解释，再商量下次怎么开口。')

    if len(comparable) == len(ORDER) and all(item.a == item.b == 0 for item in comparable):
        return dict(result,
                    fit='你们对约会要多新鲜、纪念日要多隆重，都没有明显偏向。周末可以按当天的精神来安排，累了去熟悉的小店，有兴致就绕去听场演出。'
                        '合拍的机会在于两个人都有余地提议，也都可以改主意。哪一次觉得特别开心，记住那次的小细节，比照着固定节目重演更有意思。',
                    friction='暂时看不出明显分歧，尤其是谁先邀约、要把计划定多远，两边的答卷都给当时的情形留有余地。麻烦有时恰好出在这里：临别说好下回再见，'
                             '一个以为对方过两天会挑日子，一个觉得等有空再约也行。到了周末才发现谁都没有留时间，这次错过可能只是因为那句「下回见」没有落在具体哪一天。',
                    advice='下次道别前，可以先问一句「还想再见吗，要现在挑日子，还是等排班出来？」想定下来的人提一个晚上，暂时没把握的人说清哪天能确认。'
                           '如果都觉得不着急，也可以各自照常安排。等真的想见了，谁先想到好去处谁就开口，另一个人来挑时间，把原本的一句「再约」变成日历上的一顿饭。')

    watch = _choose(comparable, Comparison.friction_priority)
    # On equally strong evidence use the fit paragraph to explore a different moment.
    fit = _choose(comparable, lambda item: (item.fit_priority(), item not in watch))
    result['fit'] = ''.join(item.fit_text() for item in fit)
    if all(item.risk for item in fit):
        result['fit'] = '仅凭这些相似反应，还看不出能让相处更轻松的共同偏好。' + result['fit']
    result['friction'] = ''.join(item.friction_text() for item in watch)
    result['advice'] = ''.join(RISK_PRACTICES[item.dim] if item.risk else item.topic.practice for item in watch)
    return result


def format_analysis(analysis):
    rows = [f"{d['name']} {d['a'] if d['a'] is not None else '缺失'}/{d['b'] if d['b'] is not None else '缺失'}"
            for d in analysis['dimensions']]
    return '\n'.join(['十维原分（2～8，我/对方）', '、'.join(rows), f"相处分析 · {analysis['basis']}",
                      '相处契合点 · ' + analysis['fit'], '需要磨合的地方 · ' + analysis['friction'],
                      '相处建议 · ' + analysis['advice']])

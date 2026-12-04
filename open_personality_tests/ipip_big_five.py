"""IPIP representation of Goldberg's Big-Five markers, 50-item sample order."""
from bisect import bisect_right

from .common import load_data, options

TITLE = '大五人格 · IPIP 50 项'
SOURCE = dict(author='International Personality Item Pool；Goldberg（1992）五因素标记的 IPIP 表征', license='公共领域英文题项，中文由本项目译自英文',
              version='IPIP-50 官方题序，2026-12-03 核对',
              url='https://ipip.ori.org/newBigFive5broadKey.htm')
PROMPT = '请按自己或人设现在通常的样子作答，可参照你认识的同性别、年龄相近的人，判断每句话描述你的准确程度。本卷为公共领域英文题项的中文译稿。'
DIMENSIONS = {
    'E': ('外向性', '分数越高，越倾向于主动与人交谈，在人群中自在地表达自己。'),
    'A': ('宜人性', '分数越高，越倾向于关心他人的处境和感受，体谅并照顾别人。'),
    'C': ('尽责性', '分数越高，越倾向于有条理地安排事情、留意细节并完成该做的事。'),
    'ES': ('情绪稳定性', '分数越高，越倾向于保持放松，情绪较少因压力或烦心事而起伏。'),
    'I': ('智力／想象力', '分数越高，越倾向于思考抽象概念、想象和产生新点子。'),
}
# Lower bounds of the four higher raw-score bands used in platform statistics.
_BAND_STARTS = (18, 26, 34, 42)
_INTERPRETATIONS = {
    'E': (
        '人多的时候，你往往喜欢在一旁听。即使有机会成为焦点，你也可能更愿意和身边的一两个人聊。',
        '刚到陌生的聚会，你可能会等别人先开口。有人和你搭上话之后，你再慢慢加入聊天。',
        '你有时会主动打开话题，有时也乐于当听众。和谁在一起、聊的是什么，都会影响你想说多少。',
        '到了新场合，你通常愿意先打个招呼。遇到聊得来的话题，你常会主动接话，让交谈继续下去。',
        '聚会里，你往往会主动找不同的人聊天。即使大家的注意力都转向你，你也多半愿意接着讲。',
    ),
    'A': (
        '和人共事时，你的注意力往往先落在事情本身，较少主动打听对方的心情或近况。',
        '别人直接说起难处时，你可能更容易留意到他们的需要。平时聊天，你较少主动追问对方过得怎么样。',
        '有时你会从对方的语气里察觉心事，有时则要等对方说出来。你们熟不熟、当时忙不忙，都可能影响你的回应。',
        '聊天时，你常会留意对方的心情。听到朋友说起难处，你多半愿意停下来，多听一会儿。',
        '你往往很快就会留意到身边人的情绪。即使手头有事，你也常愿意腾出时间陪对方聊聊。',
    ),
    'C': (
        '你做事多半是碰到哪件就先处理哪件，很少提前排好顺序。手边的东西也可能用到时再找。',
        '你可能会先动手，在做的过程中再理清步骤。收拾物品、核对细节之类的事，常会留到稍后一起处理。',
        '遇到要紧的任务，你可能会提前准备、核对细节。日常琐事则更愿意看当天的情况安排。',
        '有几件事要做时，你通常会先排个顺序。做完一项，你多半愿意花点时间检查，再转到下一项。',
        '任务还没开始，你往往已经备好东西、排好了时间。即使是例行小事，你也习惯逐项做完并核对细节。',
    ),
    'ES': (
        '几件烦心事碰在一起时，你的心情往往会跟着起伏。一件小插曲，也可能让你惦记好一阵子。',
        '计划突然有变时，你可能会先紧张起来。即便事情已经有了着落，心情有时还需要一点时间才能平复。',
        '日常的小插曲，你有时很快就能放下。碰上特别在意的事，你也可能反复琢磨，心情随之变化。',
        '平常遇到一点波折，你多半还能保持放松。即使当时心烦，事情过去后，你通常也能慢慢平静下来。',
        '即使几件不顺心的事接连发生，你的心情通常也比较平稳，一次小摩擦很少影响你接下来一整天。',
    ),
    'I': (
        '接触新话题时，你往往喜欢从看得见的事例入手。讨论转向纯粹的假设时，你可能更想知道它在生活里是什么样。',
        '有具体问题可解决时，你可能更愿意琢磨一个新点子。没有例子可参照的抽象讨论，通常较难让你一直投入。',
        '遇到感兴趣的话题，你会想象几种可能，也会找个实际例子来对照。你想把一个念头追多远，常取决于话题本身。',
        '听到一个新观点，你常会联想到别的情形，想想换个条件会怎样。即使暂时用不上，你也愿意多琢磨一会儿。',
        '一个念头常会带出好几个新点子。即便没有具体问题要解决，你也往往喜欢在脑中构想情景、推敲抽象的想法。',
    ),
}
OPTIONS = options(['非常不准确', '比较不准确', '介于准确与不准确之间', '比较准确', '非常准确'])
ITEMS = [{**q, 'options': OPTIONS} for q in load_data('ipip_big_five')]


def score(questions, answers):
    scores = dict.fromkeys(DIMENSIONS, 0)
    for question, value in zip(questions, answers):
        scores[question['dimension']] += 6 - value if question['reverse'] else value
    return {'result_value': '五维得分', 'scores': scores}


def interpret_traits(scores):
    traits = []
    for key, (name, _) in DIMENSIONS.items():
        value = scores[key]
        explanation = _INTERPRETATIONS[key][bisect_right(_BAND_STARTS, value)]
        traits.append(dict(label=name, value=value, explanation=explanation))
    return traits


def report(result):
    lines = [TITLE, '每维 10 题，反向计分后相加，范围为 10～50 分。按本次答卷原分解读。']
    for trait in interpret_traits(result['scores']):
        lines.append(f"{trait['label']} · {trait['value']} 分。{trait['explanation']}")
    return '\n'.join(lines)

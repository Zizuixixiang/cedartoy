"""IPIP representation of Goldberg's Big-Five markers, 50-item sample order."""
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
OPTIONS = options(['非常不准确', '比较不准确', '介于准确与不准确之间', '比较准确', '非常准确'])
ITEMS = [{**q, 'options': OPTIONS} for q in load_data('ipip_big_five')]


def score(questions, answers):
    scores = dict.fromkeys(DIMENSIONS, 0)
    for question, value in zip(questions, answers):
        scores[question['dimension']] += 6 - value if question['reverse'] else value
    return {'result_value': '五维得分', 'scores': scores}


def report(result):
    lines = [TITLE, '每维 10 题，反向计分后相加，范围为 10～50 分。']
    for key, (name, explanation) in DIMENSIONS.items():
        lines.append(f"{name} · {result['scores'][key]} 分。{explanation}")
    return '\n'.join(lines)

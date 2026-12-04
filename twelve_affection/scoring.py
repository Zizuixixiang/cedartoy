"""v1 纯逻辑。类型分的单位是独立匹配分；排名和配对始终使用展示舍入前的分数。"""

from fractions import Fraction
from itertools import groupby

from .content import DIMENSION_COPY, INTERACTIONS, PAIRS, PROFILES, SECONDARY_COPY
from .questions import DIMENSIONS, QUESTIONS

# 百分整数权重；负号取反向维度。声明顺序也是并列时的固定展示顺序。
WEIGHTS = {
    "重力系": {"E": 30, "G": 20, "L": -30, "S": 20},
    "浮力系": {"U": 50, "M": -30, "D": -20},
    "电波系": {"C": 55, "E": 20, "U": 15, "S": 10},
    "深海系": {"H": 45, "E": 20, "L": -20, "G": 15},
    "月光系": {"S": 45, "G": 20, "D": -20, "B": -15},
    "地雷系": {"D": 45, "M": 25, "B": 20, "J": 10},
    "郁娇系": {"J": 45, "M": 25, "D": 20, "H": 10},
    "傲沉系": {"B": 50, "H": 30, "J": 20},
    "清醒系": {"P": 50, "U": 25, "M": -15, "J": -10},
    "守护系": {"G": 55, "S": 20, "L": -15, "P": 10},
    "依赖系": {"M": 55, "U": -25, "D": 10, "S": 10},
    "轻浮系": {"L": 55, "U": 20, "E": 25},
}
RANK_WEIGHTS = (60, 25, 15)
LOW_GAP = 3


def _from_ticks(ticks):
    # 五道题各提供 0..4 格，每维满 20 格，所有结果都是精确的四分之一分。
    scores = {
        name: sum(abs(w) * (ticks[d] if w > 0 else 20 - ticks[d])
                  for d, w in weights.items()) / 20
        for name, weights in WEIGHTS.items()
    }
    ranking = sorted(WEIGHTS, key=scores.get, reverse=True)
    groups = [list(names) for _, names in groupby(ranking, key=scores.get)]
    tied = len(groups[0]) > 1
    close = scores[ranking[0]] - scores[ranking[1]] <= LOW_GAP
    return {
        "result_value": "首位并列" if tied else "前列接近" if close else ranking[0],
        "primary": None if tied else ranking[0],
        "secondary": [n for group in groups[1:] if ranking.index(group[0]) < 3 for n in group],
        "dimensions": {d: t / 20 for d, t in ticks.items()}, "scores": scores,
        "ranking": ranking, "rank_groups": groups,
        "low_separation": scores[ranking[0]] - scores[ranking[1]] <= LOW_GAP,
    }


def score_answers(questions, answers):
    if not isinstance(questions, (list, tuple)) or list(questions) != QUESTIONS:
        raise ValueError("需要本版固定题序的完整题库")
    if not isinstance(answers, (list, tuple)) or len(answers) != len(QUESTIONS):
        raise ValueError("请按题序提供完整的 60 个答案")
    ticks = dict.fromkeys(DIMENSIONS, 0)
    for q, value in zip(questions, answers):
        if type(value) is not int or not 1 <= value <= 5:
            raise ValueError(f"第{q['id']}题须为 1 至 5 的整数")
        ticks[q["dimension"]] += (6 - value if q["reverse"] else value) - 1
    return _from_ticks(ticks)


def _read_profile(result_value, detail):
    # 历史结果与新答卷走同一个计算入口，拒绝不完整或混版的持久化记录。
    dims = detail.get("dimensions") if isinstance(detail, dict) else None
    if not isinstance(dims, dict) or dims.keys() != DIMENSIONS.keys():
        raise ValueError("结果需要完整的十二维数据")
    ticks = {}
    for d in DIMENSIONS:
        v = dims[d]
        if type(v) not in (int, float) or not 0 <= v <= 1 or round(v * 20) / 20 != v:
            raise ValueError(f"{DIMENSIONS[d]}的数值与五题计分不符")
        ticks[d] = round(v * 20)
    result = _from_ticks(ticks)
    if result_value not in (result["result_value"], result["primary"], result["ranking"][0]) or result["scores"] != detail.get("scores"):
        raise ValueError("类型结果与维度计分不符")
    return result


def _distribution(result):
    """并列组平分所跨名次的总权重（第四位起为零），然后乘各自实际类型分。"""
    raw = {}
    start = 0
    for group in result["rank_groups"]:
        if start >= len(RANK_WEIGHTS):
            break
        rank_weight = Fraction(sum(RANK_WEIGHTS[start:start + len(group)]), len(group))
        for name in group:
            raw[name] = rank_weight * Fraction(result["scores"][name])
        start += len(group)
    total = sum(raw.values())
    return {k: v / total for k, v in raw.items() if v}


def get_pair(a, b):
    if not all(isinstance(name, str) and name in WEIGHTS for name in (a, b)):
        raise ValueError("请提供两个完整系名")
    pair = PAIRS[tuple(sorted((a, b)))]
    return {**pair, "components": pair["components"].copy()}


def recommendations(name):
    rows = [(other, get_pair(name, other)) for other in WEIGHTS]

    def select(descending):
        ordered = sorted(rows, key=lambda x: x[1]["score"], reverse=descending)
        field = "attraction" if descending else "friction"
        return [{"type": other, "score": pair["score"], "reason": pair[field]}
                for other, pair in ordered[:3]]

    return {"best": select(True), "hardest": select(False)}


def _dimension_notes(dims):
    # 优先呈现高低各一个；若同侧则取偏离中点最大的两项。弱信号不强作定性。
    ordered = sorted(DIMENSIONS, key=lambda d: abs(dims[d] - .5), reverse=True)
    selected = []
    for high in (True, False):
        candidates = [d for d in ordered if (dims[d] >= .65 if high else dims[d] <= .35)]
        selected += candidates[:1]
    if len(selected) == 1:
        same_side = [d for d in ordered if d not in selected and (dims[d] >= .65 or dims[d] <= .35)]
        selected += same_side[:1]
    if not selected:
        return ["各维回答都靠近中间档。可以回想最近一次想见面、想独处或想被安慰的时刻，看看当时哪一种愿望最清楚。"]
    notes = [f"{DIMENSIONS[d]} {dims[d]:.2f}/1｜{DIMENSION_COPY[d][int(dims[d] > .5)]}" for d in selected]
    pair = max(INTERACTIONS, key=lambda p: min(dims[p[0]], dims[p[1]]))
    first, second = pair
    if min(dims[first], dims[second]) >= .65:
        notes.append(f"{DIMENSIONS[first]} {dims[first]:.2f}/1 × {DIMENSIONS[second]} {dims[second]:.2f}/1　"
                     + INTERACTIONS[pair])
    return notes


def format_result(mode, result):
    result = _read_profile(result.get("result_value"), result)
    main, aux = result["ranking"][0], result["secondary"]
    scores, dims, groups = result["scores"], result["dimensions"], result["rank_groups"]
    lines = [f"【十二系情感人格 · {mode}】"]
    if len(groups) == 1:
        lines.append("十二系同分，答卷没有分出主次。下面按固定顺序展示一份示例画像和该系配对，十二系在双人计算中等权。")
    elif len(groups[0]) > 1:
        lines.append("首位并列　" + "、".join(groups[0]) + f"。以下用{main}作示例画像。")
    else:
        lines.append(f"主人格 {main}　辅人格 {'、'.join(aux)}")
        if result["low_separation"]:
            lines.append("首两系相差不超过 3 分，可并读前列画像。主辅标签只标出这次答卷的展示顺序。")
    visible = {main, *aux}
    for group in groups:
        if len(group) > 1 and visible.intersection(group) and len(groups) > 1:
            lines.append(f"并列 {scores[group[0]]:g} 分　{'、'.join(group)}（同分按固定顺序展示）")
    lines.extend(["", f"【{main} · 基础画像】", PROFILES[main], "", "【这份答卷里的你】",
                  *_dimension_notes(dims)])
    if len(groups) > 1:
        lines.extend(f"辅人格 {n}（{scores[n]:g}）　{SECONDARY_COPY[n]}" for n in aux)
    lines.extend(["", "十二维倾向（0～1）", "　".join(f"{DIMENSIONS[d]} {v:.2f}" for d, v in dims.items()),
                  "十二系独立匹配分（0～100）",
                  "　".join(f"{n} {scores[n]:g}" for n in result["ranking"])])
    recs = recommendations(main)
    for label, key in (("最适配", "best"), ("最难磨合", "hardest")):
        lines.append(f"【从{main}看 · {label}三系（趣味分）】")
        lines.extend(f"{r['type']} {r['score']} 分　{r['reason']}" for r in recs[key])
    return "\n".join(lines)


def format_stored_result(mode, result_value, detail, completed_at_label):
    return format_result(mode, {**detail, "result_value": result_value}) + f"\n完成时间：{completed_at_label}"


def _person(player_id, result, weights):
    return {"player_id": player_id, "primary": result["primary"], "secondary": result["secondary"],
            "weights": {name: float(w) for name, w in weights.items()},
            "low_separation": result["low_separation"], "all_tied": len(result["rank_groups"]) == 1}


def _compare_dimensions(a, b):
    items = []
    for d, name in DIMENSIONS.items():
        va, vb = a[d], b[d]
        items.append({"code": d, "name": name, "a": va, "b": vb, "gap": round(abs(va - vb), 2),
                      "practice": DIMENSION_COPY[d][2]})
    # 差值相同时优先更偏离中点的一对，仍相同则按固定维度序。
    items.sort(key=lambda x: (x["gap"], abs(x["a"] + x["b"] - 1)), reverse=True)
    return items


def _comparison_notes(diffs):
    if all(x["a"] == x["b"] == .5 for x in diffs):
        return [{"title": "从中点开始", "paragraphs": ["两份答卷十二项都落在中点。可以各举一个最近想被陪伴的时刻，先听听对方当时希望收到怎样的回应。"]}]
    notes = []
    for row in diffs[:2]:
        d = row["code"]
        paragraphs = []
        for side in ("a", "b"):
            value = row[side]
            if value >= .65 or value <= .35:
                paragraphs.append(f"{side.upper()}　{DIMENSION_COPY[d][int(value >= .65)]}")
            else:
                paragraphs.append(f"{side.upper()}　在这一项靠近中间，可结合当时的情境来商量。")
        paragraphs.append(row["practice"])
        notes.append({"title": f"怎样照顾两边的{row['name']}", "paragraphs": paragraphs})
    return notes


def build_compare_data(player_id_a, result_a, detail_a, player_id_b, result_b, detail_b):
    a, b = _read_profile(result_a, detail_a), _read_profile(result_b, detail_b)
    wa, wb = _distribution(a), _distribution(b)
    score = sum(x * y * get_pair(i, j)["score"] for i, x in wa.items() for j, y in wb.items())
    differences = _compare_dimensions(a["dimensions"], b["dimensions"])
    return {
        "kind": "twelve_affection_compare", "score": float(round(score, 2)),
        "player_a": _person(player_id_a, a, wa), "player_b": _person(player_id_b, b, wb),
        "pair": get_pair(a["ranking"][0], b["ranking"][0]),
        "dimension_differences": differences, "notes": _comparison_notes(differences),
    }


def format_compare(data):
    lines = [f"【十二系双人趣味匹配 · {data['score']:g} / 100】",
             "按双方的类型分布混合计算；数值表示本设计里的相处契合度。"]
    for side in ("a", "b"):
        person = data["player_" + side]
        weights = "　".join(f"{n} {w:.1%}" for n, w in person["weights"].items())
        lines.append(f"{side.upper()} · {person.get('display_name') or person['player_id']}　{weights}")
    pair = data["pair"]
    if data["player_a"]["low_separation"] or data["player_b"]["low_separation"]:
        lines.append("有答卷的前两系接近或并列，下面只选一组作阅读示例；双人分数已纳入各自的加权类型。")
    parts = pair["components"]
    lines.extend([f"【{' × '.join(pair['types'])} · 类型配对 {pair['score']} 分】",
                  f"相处节奏 {parts['pace']}/40　表达互读 {parts['expression']}/30　冲突修复 {parts['repair']}/30",
                  f"互相吸引　{pair['attraction']}", f"磨合点　{pair['friction']}",
                  f"相处建议　{pair['practice']}", "【两份答卷里的相处需要】"])
    diffs = data["dimension_differences"]
    lines.extend(f"{x['name']}　A {x['a']:.2f} / B {x['b']:.2f}（差 {x['gap']:.2f}）" for x in diffs)
    for note in data["notes"]:
        lines.append(f"【{note['title']}】")
        lines.extend(note["paragraphs"])
    return "\n".join(lines)

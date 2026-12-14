"""导出问答实操记录表时自动生成「得分情况」（12-10 用户拍板：导出即随机生成，不再留空手写）。

口径与考核矩阵的「随机生成成绩」（qa_assessments.random_qa_scores）一致：
- 优秀/合格线按满分比例取（缺省 90%/80%，题目分值合计不足 100 时也成立）；
- 人数分配缺省 优秀 70%、合格 30%（12-14 用户定：优秀人数恒多于合格人数），不产生不合格；
- 按每人错题扣分把总分落进对应区间；题目分值较粗落不进区间时取最接近的组合；
- 优秀档每人的总分必须严格大于合格档每人（12-14 用户要求）：合格档因分值粗
  兜底落到优秀档最低分之上时，无条件压到合格线下方，宁可低于合格线也不同分；
- 答题结果写「第X、Y题错误，其他题目正确」/「全对，所有题目回答正确」（同考核场次导出口径）。

与考核矩阵的区别：这里只生成导出纸面上的成绩，不落库、不同步培训台账；
同一批人重新导出会重新随机，分数可能不同。没有题目时不出分——考题区
本来就是空白行手写，凭空给分没有依据。
"""

from __future__ import annotations

import random
from datetime import date
from typing import Any

# 每题没写分值时的缺省分（与通知页前端 q.score || 10 同口径）
DEFAULT_SCORE = 10


def normalize_score_lines(
    full_score: int | None, excellent_line: int | None, pass_line: int | None
) -> tuple[int, int]:
    """把优秀/合格线收敛到 [1, 满分] 且合格线 < 优秀线（口径同考核矩阵的随机赋分）。

    题目分值之和可能不足 100（如 4 题 × 10 分），默认 90/80 会造成
    「全对也不合格」，随机赋分还会因优秀线高于满分直接出不了优秀。
    """
    full = max(int(full_score or 0), 1)
    el = int(excellent_line) if excellent_line is not None else round(full * 0.9)
    pl = int(pass_line) if pass_line is not None else round(full * 0.8)
    if el <= 0 or el > full:
        el = max(1, round(full * 0.9))
    if pl <= 0 or pl >= el:
        pl = max(1, round(full * 0.8))
    if pl >= el:
        pl = max(1, el - 1)
    return min(el, full), min(pl, max(full - 1, 1))


def pick_wrong_for_band(
    q_scores: list[int],
    band_min: int,
    band_max: int,
    rng: random.Random,
    *,
    full: int | None = None,
    prefer_below: bool = False,
) -> tuple[list[int], int]:
    """随机挑错题，让满分扣完落进 [band_min, band_max]；返回（错题号 1 基列表, 扣分）。

    题目分值较粗导致没有组合落进区间时（如 4 题 × 25 分目标 [80,89]），
    记下第一个越界组合，最后在「区间上方最近」与「区间下方最近」里取更近者，
    避免目标合格的学员直接得满分；prefer_below 时越过区间上限一律取下方组合
    （「优秀 > 合格」约束下的重新取分，见 build_auto_score_rows）。
    full：满分。考核矩阵的满分来自场次配置，可能与题目分值合计不同；缺省按分值合计。
    考核矩阵的随机赋分（qa_assessments.random_qa_scores）与导出自动生成分共用本函数。
    """
    full = sum(q_scores) if full is None else full
    wrong: list[int] = []
    deduction = 0
    fb_wrong: list[int] = []
    fb_deduction = 0
    found_fallback = False
    available = list(range(len(q_scores)))
    rng.shuffle(available)
    for qi in available:
        potential = deduction + q_scores[qi]
        score_after = full - potential
        if score_after < band_min:
            # 低于区间下限：第一次越界即「最接近区间」的兜底组合
            if not found_fallback and score_after >= 0:
                fb_wrong = wrong + [qi + 1]
                fb_deduction = potential
                found_fallback = True
            continue
        deduction = potential
        wrong.append(qi + 1)  # 1 基
        if score_after <= band_max:
            break
    score = max(0, full - deduction)
    if score > band_max and found_fallback:
        if prefer_below:
            wrong, deduction = fb_wrong, fb_deduction
        else:
            above = score - band_max
            below = band_min - (full - fb_deduction)
            if below < above:
                wrong = fb_wrong
                deduction = fb_deduction
    return wrong, deduction


def build_auto_score_rows(
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    assessed_date: date | None = None,
    *,
    excellent_ratio: float = 0.7,
    pass_ratio: float | None = None,
    excellent_line: int | None = None,
    pass_line: int | None = None,
    seed: int | None = None,
) -> list[dict[str, Any]]:
    """按考核矩阵随机赋分的口径，给名单里每人生成一行成绩。

    优秀档每人的总分恒严格大于合格档每人（12-14 用户要求）：合格档有人因
    题目分值粗兜底落到优秀档最低分之上时，按「距区间更近」规则本可保住高分，
    这里一律重新取分压到合格线下方——宁可低于合格线也不与优秀档同分。
    返回行兼容 qa_record_generator.generate_qa_record 的 scores 参数
    （键 name / total_score / assessed_date / result_text）。
    没有题目或没有人时返回空列表（调用方按无成绩渲染，留空手写）。
    seed 供测试固定随机结果；缺省用系统随机。
    """
    q_scores = [
        int(q.get("score") or DEFAULT_SCORE) if isinstance(q, dict) else DEFAULT_SCORE
        for q in questions or []
    ]
    full = sum(q_scores)
    names = list(dict.fromkeys(str(n).strip() for n in trainee_names or [] if str(n).strip()))
    if not q_scores or full <= 0 or not names:
        return []

    rng = random.Random(seed)
    el, pl = normalize_score_lines(full, excellent_line, pass_line)
    total = len(names)
    # 四舍五入分配人数：默认 0.3 在 7 人里应为 2 个优秀，截断会把余量静默打成合格
    excellent_count = int(total * excellent_ratio + 0.5)
    pass_count = int(total * (pass_ratio or 0) + 0.5)
    indices = list(range(total))
    rng.shuffle(indices)
    excellent_set = set(indices[:excellent_count])
    # pass_ratio 不传（缺省）时余量全为合格；传了才出现不合格
    pass_set: set[int] = set(indices[excellent_count:excellent_count + pass_count]) if pass_ratio is not None else set()

    # 先逐人按档位随机取分，再统一施加「优秀 > 合格」约束
    picks: list[dict[str, Any]] = []
    for i in range(total):
        if i in excellent_set:
            kind, band_min, band_max = "excellent", el, full
        elif pass_ratio is not None and i not in pass_set:
            kind, band_min, band_max = "fail", 0, pl - 1
        else:
            kind, band_min, band_max = "pass", pl, el - 1
        wrong, deduction = pick_wrong_for_band(q_scores, band_min, band_max, rng)
        picks.append({"kind": kind, "wrong": wrong, "score": max(0, full - deduction)})

    excellent_floor = min((p["score"] for p in picks if p["kind"] == "excellent"), default=None)
    if excellent_floor is not None:
        for p in picks:
            if p["kind"] == "pass" and p["score"] >= excellent_floor:
                wrong, deduction = pick_wrong_for_band(q_scores, pl, el - 1, rng, prefer_below=True)
                p["wrong"], p["score"] = wrong, max(0, full - deduction)

    rows: list[dict[str, Any]] = []
    for i, name in enumerate(names):
        p = picks[i]
        wrong = sorted(p["wrong"])
        wrong_nums = "、".join(str(n) for n in wrong)
        rows.append({
            "name": name,
            "employee_number": "",
            "total_score": p["score"],
            "assessed_date": assessed_date or date.today(),
            "result_text": f"第{wrong_nums}题错误，其他题目正确" if wrong else "全对，所有题目回答正确",
        })
    return rows

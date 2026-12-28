"""导出问答实操记录表时自动生成「得分情况」（12-10 用户拍板：导出即随机生成，不再留空手写）。

口径与考核矩阵的「随机生成成绩」（qa_assessments.random_qa_scores）一致：
- 优秀/合格线按满分比例取（缺省 90%/80%，题目分值合计不足 100 时也成立）；
- 人数分配缺省 优秀 70%、合格 30%（12-14 用户定：优秀人数恒多于合格人数），不产生不合格；
- 按每人错题扣分把总分落进对应区间；题目分值较粗落不进区间时取最接近的组合；
- 优秀档每人的总分必须严格大于合格档每人（12-14 用户要求）：合格档因分值粗
  兜底落到优秀档最低分之上时，无条件压到合格线下方，宁可低于合格线也不同分；
- 答题结果写「第X、Y题错误，其他题目正确」/「全对，所有题目回答正确」（同考核场次导出口径）；
- 满分设置（12-16 用户）：生成材料的弹窗里「满分设置」选中的人恒为满分、算进优秀人数、
  不参与随机——优秀配额先分给他们，剩下的名额才在其余人里随机（full_score_names）。
  厂级/SOP 四条链路把名单存在各自的批次/场次/登记记录/条目上，导出与写台账读同一份设置。

与考核矩阵的区别：这里只管出分规则。问答记录表的成绩首次生成后「定稿」存住
（12-15 用户：写台账要带出与纸面一致的成绩），题目和名单没变就一直沿用同一份——
重导、写台账都是同一批分数。各链路存放的位置：厂级存批次/场次上（JSON 列），
SOP 存登记记录/二级表条目上（JSON 列），培训通知页直接导出没有可挂的记录、
按内容指纹存 qa_score_blocks 表（12-15 用户：与厂级同口径）。
没有题目时不出分——考题区本来就是空白行手写，凭空给分没有依据。
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.hr.service.assessment_questions import score_number


def _unique_names(values: Iterable[Any] | None) -> list[str]:
    """名单规整：去首尾空格、去空、按出现顺序去重（记录表上的受训人行就这么压掉同名重复）。"""
    return list(dict.fromkeys(str(n).strip() for n in values or [] if str(n).strip()))


def normalize_score_lines(
    full_score: int | float | None, excellent_line: int | None, pass_line: int | None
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
    q_scores: list[int | float],
    band_min: int | float,
    band_max: int | float,
    rng: random.Random,
    *,
    full: int | float | None = None,
    prefer_below: bool = False,
) -> tuple[list[int], int | float]:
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
    deduction: int | float = 0
    fb_wrong: list[int] = []
    fb_deduction: int | float = 0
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
    full_score_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """按考核矩阵随机赋分的口径，给名单里每人生成一行成绩。

    优秀档每人的总分恒严格大于合格档每人（12-14 用户要求）：合格档有人因
    题目分值粗兜底落到优秀档最低分之上时，按「距区间更近」规则本可保住高分，
    这里一律重新取分压到合格线下方——宁可低于合格线也不与优秀档同分。
    full_score_names 是「满分设置」选中的人（12-16 用户）：恒为满分（全对）、算进优秀人数、
    不参与随机——优秀配额先分给他们，剩下的名额才在其余人里随机；他们比优秀配额还多时，
    其余人一个优秀名额都不剩。只认名单上的人（设置里留着、但已不在名单上的不起作用）；
    没设满分名单时结果与从前完全一致。
    返回行兼容 qa_record_generator.generate_qa_record 的 scores 参数
    （键 name / total_score / assessed_date / result_text）。
    没有题目或没有人时返回空列表（调用方按无成绩渲染，留空手写）。
    seed 供测试固定随机结果；缺省用系统随机。
    """
    q_scores = [
        score_number(q.get("score")) if isinstance(q, dict) else 0
        for q in questions or []
    ]
    full = sum(q_scores)
    names = _unique_names(trainee_names)
    if not q_scores or full <= 0 or not names:
        return []
    fixed = set(_unique_names(full_score_names))

    rng = random.Random(seed)
    el, pl = normalize_score_lines(full, excellent_line, pass_line)
    total = len(names)
    # 四舍五入分配人数：默认 0.3 在 7 人里应为 2 个优秀，截断会把余量静默打成合格
    excellent_count = int(total * excellent_ratio + 0.5)
    pass_count = int(total * (pass_ratio or 0) + 0.5)
    rest = [i for i, n in enumerate(names) if n not in fixed]
    rng.shuffle(rest)
    rand_excellent = min(max(excellent_count - len(fixed & set(names)), 0), len(rest))
    excellent_set = {i for i, n in enumerate(names) if n in fixed} | set(rest[:rand_excellent])
    rand_pass = min(pass_count, len(rest) - rand_excellent)
    # pass_ratio 不传（缺省）时余量全为合格；传了才出现不合格
    pass_set: set[int] = set(rest[rand_excellent:rand_excellent + rand_pass]) if pass_ratio is not None else set()

    # 先逐人按档位随机取分，再统一施加「优秀 > 合格」约束
    picks: list[dict[str, Any]] = []
    for i in range(total):
        if names[i] in fixed:
            picks.append({"kind": "excellent", "wrong": [], "score": full})
            continue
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

    # 没有优秀档时（如 excellent_ratio=0）上面整段不执行，rows 必须在分支外初始化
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


def _score_sig(
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    full_score_names: list[str] | None = None,
) -> dict[str, Any]:
    """成绩的适用范围指纹（题目内容+分值、去重后的名单、名单上设了满分的人），JSON 可存可比。

    满分名单只在设了（且名单上确有这些人）时才进指纹：没设的保持从前的形状，
    满分设置上线前已定稿的块照样认得出来、不会被整批重新定稿。
    """
    names = _unique_names(trainee_names)
    sig: dict[str, Any] = {
        "questions": [
            [
                str(q.get("question") or "") if isinstance(q, dict) else "",
                score_number(q.get("score")) if isinstance(q, dict) else 0,
            ]
            for q in questions or []
        ],
        "names": names,
    }
    fixed = set(_unique_names(full_score_names))
    applied = [n for n in names if n in fixed]
    if applied:
        sig["full_score_names"] = applied
    return sig


def ensure_stored_score_rows(
    stored: dict[str, Any] | None,
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str],
    assessed_date: date | None = None,
    *,
    seed: int | None = None,
    full_score_names: list[str] | None = None,
) -> dict[str, Any] | None:
    """问答记录表成绩「定稿」（12-15 用户：写台账要带出与纸面一致的成绩）。

    stored 是调用方存住的定稿（形状 {"sig":…, "rows":[{name,total_score,result_text,…}]}）：
    题目、名单和满分设置都没变就直接沿用——重导、写台账都是同一批分数；任一变了才重新生成，
    由调用方把返回值存回去。返回 None = 没有题目或没有人，无从出分（调用方原样存）。
    seed 供测试固定随机结果；full_score_names 见 build_auto_score_rows。
    """
    sig = _score_sig(questions, trainee_names, full_score_names)
    if stored and stored.get("sig") == sig and stored.get("rows"):
        # 题目、名单、满分设置都没变：分数沿用，考核日期按这一次的刷新（改期不重新随机）
        return _refresh_assessed_date(stored, assessed_date)
    rows = build_auto_score_rows(
        questions, trainee_names, assessed_date, seed=seed, full_score_names=full_score_names,
    )
    if not rows:
        return None
    # 存进 JSON 列：日期转 ISO 文本（format_doc_date 认），只留渲染/带成绩要用的键
    return {"sig": sig, "rows": [
        {
            "name": r["name"],
            "total_score": r["total_score"],
            "result_text": r["result_text"],
            "assessed_date": (
                r["assessed_date"].isoformat()
                if isinstance(r.get("assessed_date"), date) else r.get("assessed_date")
            ),
        }
        for r in rows
    ]}


def narrowed_score_rows_for(
    stored: dict[str, Any] | None,
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    assessed_date: date | None = None,
    *,
    full_score_names: list[str] | None = None,
) -> list[dict[str, Any]] | None:
    """品种收窄下的成绩行（2026-12-21 用户「不可改动别人的信息」）：只给这批人出分，
    不改写共享定稿块（调用方不得把结果存回 score_rows——别人的行保持原样）。

    题目没变、且定稿块盖得住这批人（每人都在块里、满分状态与现在的设置一致）→
    沿用块里的行（纸面一致性）；盖不住 → 只给这批人现随机一份（不含别人）。
    返回 [{name,total_score,result_text,assessed_date}]（与定稿块行的键一致）；
    None = 无题或无人，调用方不写成绩。
    """
    if not questions:
        return None
    names = _unique_names(trainee_names)
    if not names:
        return None
    fixed = set(_unique_names(full_score_names))
    q_sig = _score_sig(questions, [])["questions"]
    if stored and stored.get("rows") and (stored.get("sig") or {}).get("questions") == q_sig:
        by_name = {str(r.get("name")): r for r in stored["rows"]}
        block_full = set(_unique_names((stored.get("sig") or {}).get("full_score_names")))
        if (
            all(n in by_name for n in names)
            and all((n in block_full) == (n in fixed) for n in names)
        ):
            return [
                {
                    **by_name[n],
                    "assessed_date": (
                        assessed_date.isoformat() if assessed_date else by_name[n].get("assessed_date")
                    ),
                }
                for n in names
            ]
    rows = build_auto_score_rows(
        questions, names, assessed_date, full_score_names=full_score_names,
    )
    if not rows:
        return None
    return [
        {
            "name": r["name"],
            "total_score": r["total_score"],
            "result_text": r["result_text"],
            "assessed_date": (
                r["assessed_date"].isoformat()
                if isinstance(r.get("assessed_date"), date) else r.get("assessed_date")
            ),
        }
        for r in rows
    ]


def _refresh_assessed_date(
    block: dict[str, Any], assessed_date: date | None,
) -> dict[str, Any]:
    """沿用定稿块时把每行的考核日期换成这一次的（分数不动）。

    指纹里不含日期：改了一级培训日期 / 转训日期再重导，表头是新的日期，受训人「考核日期」
    不能还停在第一次出纸那天。日期没变就原样返回（同一个对象），变了返回新字典，
    不改调用方传进来的块。
    """
    if assessed_date is None or not block.get("rows"):
        return block
    iso = assessed_date.isoformat()
    if all(r.get("assessed_date") == iso for r in block["rows"]):
        return block
    return {**block, "rows": [{**r, "assessed_date": iso} for r in block["rows"]]}


def _questions_covered(current: list[Any], paper: list[Any]) -> bool:
    """纸面上的题目是否盖住这批题目（按 题干+分值 比，不问顺序）；这批题目是空的算没盖住。"""
    return bool(current) and {tuple(q) for q in current} <= {tuple(q) for q in paper}


def stored_scores_for(
    stored: dict[str, Any] | None,
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    full_score_names: list[str] | None = None,
    *,
    source_key: str | None = None,
    source_file_nos: list[str] | None = None,
) -> dict[str, int] | None:
    """从一份定稿块里按姓名取这批人的总分；题目变了、或缺任何一个人，返回 None（调用方重新定稿）。

    写台账用（SOP 二级表条目）：条目单独出过记录表（块里名单就是条目名单），或者并进
    多条合并的一套材料出过（块里名单是并集、盖住条目名单），都沿用纸面上已印的分数。
    题目：块是条目自己那张纸时要求逐题相等。块是合并出纸的（顶层 sources 记着每条条目出纸时
    各自登记的 SOP 编号）要传 source_key（条目 ID）和 source_file_nos（这条登记现在的编号）：
    编号没变、且这条登记现在的题目都在纸上，就照纸带出——纸面题目是各登记的并集，拿本条目
    单独查出来的题目逐题相等来比永远对不上，合并出过纸的条目会被整份重新随机，台账就和
    纸面不是一份了；编号变了（增删 SOP）或题库改了题（纸上有、现在没有的题不算）仍返回 None。
    满分设置以当前的为准：设了满分的人块里也必须是满分；块里名单就是这批人时（条目自己
    出的纸）还要求两边完全一致——定稿后改过满分名单的，返回 None 重新定稿，台账跟新设置走。
    合并出纸的块（名单是并集）只做前一条：别的条目设的满分已经在纸上印成满分，照纸带出。
    """
    if not stored or not stored.get("rows"):
        return None
    sig = stored.get("sig") or {}
    q_sig = _score_sig(questions, [])["questions"]
    paper_q = sig.get("questions") or []
    # 合并出纸的块在顶层记着 sources（{条目 ID: 出纸时那条登记的 SOP 编号}），不进指纹
    sources = stored.get("sources")
    if isinstance(sources, dict) and source_key is not None:
        merged_source_ok = (
            (sources.get(source_key) or None) == (source_file_nos or None)
            and _questions_covered(q_sig, paper_q)
        )
        if not merged_source_ok:
            return None
    elif paper_q != q_sig:
        return None
    by_name = {str(r.get("name")): r.get("total_score") for r in stored["rows"]}
    names = _unique_names(trainee_names)
    if not names or any(n not in by_name for n in names):
        return None
    fixed = set(_unique_names(full_score_names))
    block_full = set(_unique_names(sig.get("full_score_names")))
    want = {n for n in names if n in fixed}
    if not want <= block_full or (sig.get("names") == names and block_full != want):
        return None
    return {n: by_name[n] for n in names}


def _same_score_row(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """两行定稿是不是同一个分数（只比纸面上印的得分情况与总分，考核日期不参与）。"""
    return (
        a.get("total_score") == b.get("total_score")
        and a.get("result_text") == b.get("result_text")
    )


def merge_stored_score_rows(
    blocks: list[dict[str, Any] | None],
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    full_score_names: list[str] | None = None,
    assessed_date: date | None = None,
) -> dict[str, Any] | None:
    """多条二级表条目各存了一份定稿、现在要合并出一套材料时，从这些块拼出这份名单的成绩。

    题目与本次一致的块合起来盖住本次名单才拼——每人沿用已定稿的分数，合并出纸、
    或者反过来单独重导其中一条，都不会让谁换分。同一个人出现在几块里时分数必须一致
    （同一次合并出纸存到各条目上的就是同一份）；分数打架或盖不住，返回 None，
    由调用方按整份名单重新定稿。
    满分设置以当前的为准（full_score_names = 各条目满分名单的并集）：名单上每个人
    「定稿时是不是满分」必须与「现在有没有设满分」一致，否则拼出来的分数不作数。
    拼出来的块考核日期按这一次的（assessed_date），分数不动。
    """
    q_sig = _score_sig(questions, [])["questions"]
    names = _unique_names(trainee_names)
    fixed = set(_unique_names(full_score_names))
    by_name: dict[str, dict[str, Any]] = {}
    was_full: set[str] = set()
    for block in blocks:
        if not block or not block.get("rows") or (block.get("sig") or {}).get("questions") != q_sig:
            continue
        block_full = set(_unique_names((block.get("sig") or {}).get("full_score_names")))
        for row in block["rows"]:
            name = str(row.get("name"))
            if name in by_name and not _same_score_row(by_name[name], row):
                return None
            by_name.setdefault(name, row)
            if name in block_full:
                was_full.add(name)
    if not names or any(n not in by_name for n in names):
        return None
    if any((n in was_full) != (n in fixed) for n in names):
        return None
    return _refresh_assessed_date(
        {"sig": _score_sig(questions, names, full_score_names), "rows": [by_name[n] for n in names]},
        assessed_date,
    )


# ─── 定稿的并发保护 ───
#
# 首次定稿是「读空 → 随机 → 写回、请求结束提交」：两个人同时首次导出同一场，各出一份、
# 后提交的覆盖，两个人手里的纸面分数不一样。通知页按内容指纹存 qa_score_blocks，靠
# 唯一索引 + 保存点处理（training_assessment_exports._save_score_block）；厂级 / SOP 的定稿
# 挂在已有的批次 / 场次 / 登记记录行上，定稿前先 SELECT … FOR UPDATE 锁住这些行——后到的
# 等先来的提交，再读到的就是已定稿的那份，沿用即可。锁保持到调用方提交。


async def lock_score_row(
    session: AsyncSession, where: ColumnElement[bool], column: InstrumentedAttribute[Any],
) -> dict[str, Any] | None:
    """锁住这一行并取回定稿成绩在库里的现值（单行：批次 / 场次 / 登记记录）。

    只 select 这一列、不走身份映射：ORM 对象上可能还是本事务早先读到的空值，
    这里拿到的一定是别人提交之后的现值；调用方随后把定稿块整体赋回 ORM 对象。
    """
    value = (
        await session.execute(select(column).where(where).with_for_update())
    ).scalar_one_or_none()
    return value if isinstance(value, dict) else None


async def lock_score_rows(
    session: AsyncSession, where: ColumnElement[bool],
    key: InstrumentedAttribute[Any], column: InstrumentedAttribute[Any],
) -> dict[Any, dict[str, Any] | None]:
    """同 lock_score_row，一次锁多行并返回 {主键: 定稿块}（二级表条目合并出纸）。

    按主键排序加锁：两个人勾选的条目顺序不同时也不会互相等死锁。
    """
    rows = (
        await session.execute(
            select(key, column).where(where).order_by(key).with_for_update()
        )
    ).all()
    return {r[0]: (r[1] if isinstance(r[1], dict) else None) for r in rows}


def score_block_key(
    questions: list[dict[str, Any]] | None,
    trainee_names: list[str] | None,
    training_date: date | None = None,
) -> str:
    """定稿块的查找键：题目内容+分值、去重名单、培训日期的 SHA-256（64 位十六进制）。

    培训通知页直接导出记录表没有可挂的记录（厂级有批次、SOP 有登记记录），按这个键
    存取定稿——同一场培训（同题、同名单、同日期）重导拿到同一份分数；换了培训日期
    就是另一场，各定各的稿。
    """
    payload = json.dumps(
        {**_score_sig(questions, trainee_names),
         "date": training_date.isoformat() if training_date else ""},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

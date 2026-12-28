"""问答实操记录表导出时自动生成「得分情况」（12-10 用户拍板：导出即随机生成，不再留空手写）。

业务背景：厂级培训一级/二级材料、SOP 全套材料、培训通知页直出导出这四条链路出的
问答实操记录表，得分情况/考核日期/总分原来一律留空现场手写；用户要导出即带成绩。
口径与考核矩阵的「随机生成成绩」一致：优秀线/合格线按满分比例取（90%/80%），缺省
优秀 70%、合格 30%（优秀人数多于合格人数）、不产生不合格，答题结果按错题写明。
没有题目时不出分（考题区本来就是空白行手写），考核矩阵录成绩的导出路径不受影响。
"""

from datetime import date
from io import BytesIO
from uuid import uuid4

import pytest
from docx import Document

from app.modules.hr.service.qa_auto_scores import (
    build_auto_score_rows,
    ensure_stored_score_rows,
    merge_stored_score_rows,
    normalize_score_lines,
    score_block_key,
    stored_scores_for,
)

# 5 题 × 10 分 = 满分 50（用户走查截图里就是这套：SOP-QA-005 的 5 道题）
QUESTIONS = [
    {"file_no": "SOP-QA-005", "question": f"第{i}题考点", "answer": "答案", "score": 10}
    for i in range(1, 6)
]
ASSESSED = date(2026, 12, 10)


def _trainee_row(doc_bytes: bytes, name: str) -> list[str]:
    """从生成的记录表里取出某位受训人那一行，压掉合并格子产生的连续重复文本。

    受训人区一行在 XML 里是 9 个格子（姓名×2 / 得分情况×4 / 考核日期×2 / 总分×1），
    压掉连续重复后就是语义上的 4 列：姓名、得分情况、考核日期、总分。
    默认模板是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行都要找。
    """
    for table in Document(BytesIO(doc_bytes)).tables:
        for row in table.rows:
            cells = [c.text for c in row.cells]
            if cells[0].strip() == name:
                return [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
    raise AssertionError(f"没找到受训人 {name} 的行")


def test_no_questions_or_names_returns_empty() -> None:
    """没有题目（或没有人）时不出分。

    考题区是空白行手写的记录表，凭空给分没有依据；名单为空也没有可生成的对象。
    """
    assert build_auto_score_rows([], ["张三"], ASSESSED) == []
    assert build_auto_score_rows(QUESTIONS, [], ASSESSED) == []
    assert build_auto_score_rows(QUESTIONS, ["", "  "], ASSESSED) == []


def test_default_ratio_produces_excellent_majority_and_no_fail() -> None:
    """缺省比例（优秀 70%、合格 30%，优秀人数多于合格人数）的人数分配和分数区间。

    7 人场次按四舍五入应为 5 个优秀；满分 50 的优秀线是 45、合格线 40，
    所以优秀=满分 50 全对，其余 2 人总分不低于 40（合格），且没有不合格。
    """
    names = ["甲", "乙", "丙", "丁", "戊", "己", "庚"]
    rows = build_auto_score_rows(QUESTIONS, names, ASSESSED, seed=1)
    assert [r["name"] for r in rows] == names  # 保序
    excellent = [r for r in rows if r["total_score"] == 50]
    assert len(excellent) == 5  # int(7 * 0.7 + 0.5)
    assert all(r["result_text"] == "全对，所有题目回答正确" for r in excellent)
    assert all(40 <= r["total_score"] < 45 for r in rows if r["total_score"] < 50)


def test_result_text_cites_valid_wrong_question_numbers() -> None:
    """答题结果写法：有错题写「第X题错误，其他题目正确」，题号是有效且升序的 1 基题号。"""
    rows = build_auto_score_rows(QUESTIONS, ["甲", "乙", "丙", "丁", "戊", "己", "庚"], ASSESSED, seed=2)
    with_wrong = [r for r in rows if "题错误" in r["result_text"]]
    assert with_wrong, "7 人里按缺省比例应有非优秀（带错题）的行"
    for row in with_wrong:
        nums = row["result_text"].replace("第", "").replace("题错误，其他题目正确", "").split("、")
        assert nums == sorted(nums, key=int)  # 题号升序
        assert all(1 <= int(n) <= 5 for n in nums)  # 落在题号范围内
        assert row["total_score"] == 50 - 10 * len(nums)  # 每错一题扣该题分值


def test_assessed_date_passed_through_or_defaults_to_today() -> None:
    """考核日期：调用方传了培训日期就照写（材料口径=考核日期跟培训日期），没传用今天。"""
    rows = build_auto_score_rows(QUESTIONS, ["甲"], ASSESSED, seed=3)
    assert rows[0]["assessed_date"] == ASSESSED
    fallback = build_auto_score_rows(QUESTIONS, ["甲"], None, seed=3)
    assert fallback[0]["assessed_date"] == date.today()


def test_duplicate_and_blank_names_are_deduped_in_order() -> None:
    """名单去重保序：重名（含前后空格）只出一行，空白名剔除，首次出现的顺序保留。"""
    rows = build_auto_score_rows(QUESTIONS, ["乙", "甲", "", "甲", " 乙 "], ASSESSED, seed=4)
    assert [r["name"] for r in rows] == ["乙", "甲"]


def test_same_seed_reproduces_same_scores() -> None:
    """同 seed 出同一套分数（测试可复现；真实导出用系统随机，首次生成后由调用方定稿存住）。"""
    names = ["甲", "乙", "丙", "丁"]
    first = build_auto_score_rows(QUESTIONS, names, ASSESSED, seed=7)
    second = build_auto_score_rows(QUESTIONS, names, ASSESSED, seed=7)
    assert first == second


def test_normalize_lines_scale_down_for_small_full_score() -> None:
    """满分不足 100 时优秀/合格线按比例收敛：50 分 → 45/40，10 分 → 9/8，且合格线 < 优秀线。"""
    assert normalize_score_lines(50, None, None) == (45, 40)
    assert normalize_score_lines(10, None, None) == (9, 8)
    el, pl = normalize_score_lines(20, None, None)
    assert pl < el <= 20


def test_generate_qa_record_auto_fills_score_columns() -> None:
    """记录表生成器开 auto_fill_scores 后，受训人行写上得分情况/考核日期/总分。

    没传 scores 但有题目时才自动生成；这是厂级/SOP/通知页四条导出链路共用的新口径。
    """
    from app.modules.hr.service.qa_record_generator import generate_qa_record

    buf = generate_qa_record(
        training_content="GMPs 培训", training_date=ASSESSED, training_department="质量控制部（QC部）",
        questions=QUESTIONS, trainee_names=["沈娜", "何恩翔"],
        auto_fill_scores=True,
    )
    for name in ("沈娜", "何恩翔"):
        parts = _trainee_row(buf.getvalue(), name)
        assert parts[0] == name
        assert "题错误" in parts[1] or "全对" in parts[1], f"{name} 的得分情况应写明答题结果：{parts}"
        assert "2026.12.10" in parts[2], f"{name} 的考核日期应写成点分日期：{parts}"
        assert parts[3].strip(), f"{name} 的总分不应为空：{parts}"


def test_generate_qa_record_explicit_scores_win_over_auto_fill() -> None:
    """调用方传了真实成绩（考核矩阵录入）时，auto_fill_scores 不得覆盖——已录成绩是权威数据。"""
    from app.modules.hr.service.qa_record_generator import generate_qa_record

    buf = generate_qa_record(
        training_content="GMPs 培训", training_date=ASSESSED,
        questions=QUESTIONS, trainee_names=["沈娜"],
        scores=[{"name": "沈娜", "total_score": 23, "assessed_date": ASSESSED, "result_text": "第1、2、3题错误，其他题目正确"}],
        auto_fill_scores=True,
    )
    parts = _trainee_row(buf.getvalue(), "沈娜")
    assert "23" in parts[3]
    assert "第1、2、3题错误" in parts[1]


def test_generate_qa_record_without_questions_stays_blank() -> None:
    """没题目时即使开了 auto_fill_scores，得分也留空——和考题区空白行手写保持一致。"""
    from app.modules.hr.service.qa_record_generator import generate_qa_record

    buf = generate_qa_record(
        training_content="GMPs 培训", training_date=ASSESSED,
        questions=[], trainee_names=["沈娜"],
        auto_fill_scores=True,
    )
    parts = _trainee_row(buf.getvalue(), "沈娜")
    assert parts == ["沈娜", ""], f"无题目时应留空手写：{parts}"


def test_random_module_default_path_still_works_without_seed() -> None:
    """不传 seed（真实导出路径）也能正常出分行，且每行分数落在合法区间。"""
    names = [f"员工{i}" for i in range(12)]
    rows = build_auto_score_rows(QUESTIONS, names, ASSESSED)
    assert len(rows) == 12
    assert all(0 <= r["total_score"] <= 50 for r in rows)


def test_excellent_strictly_above_pass_with_single_coarse_question() -> None:
    """「优秀 > 合格」规则：优秀档每人的总分必须严格大于合格档每人。

    1 题 100 分是最极端的粗分值——唯一可选分数只有 100/0，旧口径按「距区间更近」
    兜底时合格档也拿满分，与优秀档同分；现在合格档压到合格线（80）下方：
    10 人 × 缺省优秀 70% 恰好 7 人 100 分（全对），其余 3 人 0 分（第1题错误）。
    """
    coarse = [{"file_no": "X", "question": "唯一一道题", "answer": "答案", "score": 100}]
    rows = build_auto_score_rows(coarse, [f"员工{i}" for i in range(10)], ASSESSED, seed=11)
    scores = [r["total_score"] for r in rows]
    assert scores.count(100) == 7, f"应恰好缺省优秀 70% 的人数得满分：{scores}"
    assert all(s == 0 for s in scores if s != 100), f"其余人应压到合格线下方：{scores}"
    for r in rows:
        expected = "全对，所有题目回答正确" if r["total_score"] == 100 else "第1题错误，其他题目正确"
        assert r["result_text"] == expected, f"答题结果要与总分对得上：{r}"


def test_excellent_above_pass_across_seeds_and_coarse_question_sets() -> None:
    """跨 100 个种子守住规则：优秀线以上的人数恒等于优秀率分配数，且优秀档最低分
    严格高于其余人最高分。

    用 10/8/2 的粗分值题组（满分 20，合格档常被兜底顶到 18 与优秀档同分），
    防止将来改动把这条规则改回去。
    """
    coarse = [
        {"file_no": "X", "question": f"第{i}题", "answer": "答案", "score": s}
        for i, s in enumerate([10, 8, 2], start=1)
    ]
    names = [f"员工{i}" for i in range(7)]
    for seed in range(100):
        rows = build_auto_score_rows(coarse, names, ASSESSED, seed=seed)
        scores = [r["total_score"] for r in rows]
        excellent = [s for s in scores if s >= 18]  # 优秀线 round(20*0.9)=18
        others = [s for s in scores if s < 18]
        assert len(excellent) == 5, f"seed={seed} 优秀线以上应恰好 int(7*0.7+0.5)=5 人：{scores}"
        assert excellent and others and min(excellent) > max(others), \
            f"seed={seed} 优秀档必须严格高于其余档：{scores}"


def test_rule_applies_when_fail_band_exists() -> None:
    """有不合格档（显式传比例）时分数规则同样成立：优秀档恒高于其余档，不合格档照旧落合格线下。

    显式传优秀率 30% + 合格率 50% 照传的算（缺省 70/30 只在不传时生效）：
    1 题 100 分下 3 人满分优秀，其余 7 人（含不合格档）全部 0 分——
    粗分值下合格档同样被压到线下，分数规则优先。
    """
    coarse = [{"file_no": "X", "question": "唯一一道题", "answer": "答案", "score": 100}]
    rows = build_auto_score_rows(
        coarse, [f"员工{i}" for i in range(10)], ASSESSED,
        excellent_ratio=0.3, pass_ratio=0.5, seed=5,
    )
    scores = [r["total_score"] for r in rows]
    assert scores.count(100) == 3, f"优秀应恰好 3 人：{scores}"
    assert all(s == 0 for s in scores if s != 100), f"合格/不合格档都应低于优秀档：{scores}"


def test_fine_grained_questions_keep_original_distribution() -> None:
    """常规分值（5×10）下规则不改变既有分布：优秀恒满分全对，其余落 [40,44] 合格区间。"""
    names = [f"员工{i}" for i in range(7)]
    for seed in range(30):
        rows = build_auto_score_rows(QUESTIONS, names, ASSESSED, seed=seed)
        scores = [r["total_score"] for r in rows]
        assert scores.count(50) == 5, f"seed={seed}：{scores}"
        assert all(40 <= s < 45 for s in scores if s != 50), f"seed={seed}：{scores}"


# ── 定稿成绩（12-15 用户：写台账要带出与纸面一致的成绩，厂级问答记录表改定稿存住） ──


def test_ensure_stored_reuses_frozen_rows_when_scope_unchanged() -> None:
    """定稿成绩：题目和名单都没变时沿用存住的那份，不重新随机。

    重导问答记录表、写台账要的是同一批分数；只有题目/名单变了才重新定稿。
    """
    names = ["甲", "乙", "丙", "丁"]
    frozen = ensure_stored_score_rows(None, QUESTIONS, names, ASSESSED, seed=7)
    assert frozen and frozen["rows"]
    # 不给 seed 再取一次：走的是沿用分支，原样返回存住的对象
    again = ensure_stored_score_rows(frozen, QUESTIONS, names, ASSESSED)
    assert again is frozen


def test_ensure_stored_regenerates_when_questions_or_names_change() -> None:
    """题目或名单变了就重新定稿（返回新块，由调用方存回）。

    改题/换人后旧成绩对不上新纸面，重新生成一份才是同口径。
    """
    frozen = ensure_stored_score_rows(None, QUESTIONS, ["甲", "乙"], ASSESSED, seed=7)
    re_questions = ensure_stored_score_rows(frozen, QUESTIONS[:4], ["甲", "乙"], ASSESSED, seed=7)
    assert frozen is not None and re_questions is not None
    assert re_questions["sig"]["questions"] != frozen["sig"]["questions"]
    re_names = ensure_stored_score_rows(frozen, QUESTIONS, ["甲", "乙", "丙"], ASSESSED, seed=7)
    assert re_names is not None
    assert re_names["sig"]["names"] == ["甲", "乙", "丙"]
    assert [r["name"] for r in re_names["rows"]] == ["甲", "乙", "丙"]


def test_ensure_stored_returns_none_without_questions_or_names() -> None:
    """没有题目（或没有人）时返回 None：无从出分，调用方原样存（纸面留空手写）。"""
    assert ensure_stored_score_rows(None, [], ["甲"], ASSESSED) is None
    assert ensure_stored_score_rows(None, QUESTIONS, [], ASSESSED) is None
    assert ensure_stored_score_rows({"sig": {}, "rows": []}, [], ["甲"], ASSESSED) is None


# ── 定稿块按姓名取分 / 多块拼接 / 内容指纹（SOP 二级表与通知页直接导出用） ──


def test_stored_scores_for_requires_same_questions_and_full_coverage() -> None:
    """按姓名从定稿块取分：题目没变、且块里名单盖住这批人才给分。

    SOP 二级表条目单独出过记录表（名单相等）、或并进多条合并的一套材料出过
    （块里名单是并集）都要能取到，写台账才带得出纸面上的分数；题目变了或缺人
    返回 None，由调用方重新定稿。
    """
    frozen = ensure_stored_score_rows(None, QUESTIONS, ["甲", "乙", "丙"], ASSESSED, seed=7)
    assert frozen is not None
    by_name = {r["name"]: r["total_score"] for r in frozen["rows"]}
    assert stored_scores_for(frozen, QUESTIONS, ["甲", "乙", "丙"]) == by_name
    # 块里名单是并集：只取其中两人，分数与整份定稿一致
    subset = stored_scores_for(frozen, QUESTIONS, ["丙", "甲"])
    assert subset == {"丙": by_name["丙"], "甲": by_name["甲"]}
    assert stored_scores_for(frozen, QUESTIONS[:4], ["甲"]) is None  # 题目变了
    assert stored_scores_for(frozen, QUESTIONS, ["甲", "丁"]) is None  # 丁不在这份定稿里
    assert stored_scores_for(None, QUESTIONS, ["甲"]) is None  # 还没出过记录表


def test_merge_stored_score_rows_keeps_each_persons_own_scores() -> None:
    """两条目各出过记录表、现在合并成一套材料：两块盖住这份名单就沿用各自已定稿的分数。

    合并出纸不能让谁换分；拼出的块按整份名单记指纹。
    """
    first = ensure_stored_score_rows(None, QUESTIONS, ["甲", "乙"], ASSESSED, seed=1)
    second = ensure_stored_score_rows(None, QUESTIONS, ["丙"], ASSESSED, seed=2)
    assert first is not None and second is not None
    merged = merge_stored_score_rows([first, second], QUESTIONS, ["甲", "乙", "丙"])
    assert merged is not None
    assert merged["sig"]["names"] == ["甲", "乙", "丙"]
    assert [(r["name"], r["total_score"]) for r in merged["rows"]] == [
        (r["name"], r["total_score"]) for r in first["rows"] + second["rows"]
    ]
    # 合并出纸存到各条目上的是同一份块：之后再单独重导其中一条，只取这条的人员、分数不变
    alone = merge_stored_score_rows([merged, merged], QUESTIONS, ["丙"])
    assert alone is not None
    assert [r["name"] for r in alone["rows"]] == ["丙"]
    assert alone["rows"] == second["rows"]
    # 拼出的块对单条条目而言盖住了它的名单，写台账取得到分
    assert stored_scores_for(merged, QUESTIONS, ["丙"]) is not None


def test_merge_stored_score_rows_refuses_when_scores_would_change() -> None:
    """拼不了就不拼：有人没出过纸、同一个人在两块里分数打架，返回 None 重新定稿。

    这些情况没法让每个人同时沿用已有分数；题目不同的块不参与拼接（当作没有）。
    """
    frozen = ensure_stored_score_rows(None, QUESTIONS, ["甲"], ASSESSED, seed=1)
    assert frozen is not None
    sig = frozen["sig"]
    top = {"name": "甲", "total_score": 50, "result_text": "全对，所有题目回答正确", "assessed_date": "2026-12-10"}
    low = {"name": "甲", "total_score": 40, "result_text": "第1题错误，其他题目正确", "assessed_date": "2026-12-10"}
    a_top = {"sig": sig, "rows": [top]}
    a_low = {"sig": sig, "rows": [low]}

    assert merge_stored_score_rows([a_top], QUESTIONS, ["甲", "乙"]) is None  # 乙没出过纸
    assert merge_stored_score_rows([a_top, a_low], QUESTIONS, ["甲"]) is None  # 甲在两块里分数不同
    assert merge_stored_score_rows([], QUESTIONS, ["甲"]) is None  # 都没出过纸
    assert merge_stored_score_rows([None, a_top], QUESTIONS, ["甲"]) is not None  # 没定稿过的条目不影响
    # 题目不同的块不参与：只剩它就等于没出过纸
    assert merge_stored_score_rows([a_top], QUESTIONS[:4], ["甲"]) is None


def test_score_block_key_tracks_questions_names_and_date() -> None:
    """内容指纹：题目、名单、培训日期任一变化就是另一个键；空白名与重复名不影响。

    通知页直接导出按这个键存取定稿——同一场培训（同题、同名单、同日期）重导同分，
    换了培训日期就是另一场。名单顺序与纸面行序一致，算进指纹。
    """
    base = score_block_key(QUESTIONS, ["甲", "乙"], ASSESSED)
    assert len(base) == 64
    assert base == score_block_key([dict(q) for q in QUESTIONS], [" 甲 ", "乙", "甲", ""], ASSESSED)
    assert base != score_block_key(QUESTIONS, ["甲", "乙"], date(2026, 12, 11))
    assert base != score_block_key(QUESTIONS, ["甲", "丙"], ASSESSED)
    assert base != score_block_key(QUESTIONS[:4], ["甲", "乙"], ASSESSED)
    assert base != score_block_key(QUESTIONS, ["乙", "甲"], ASSESSED)


# ── 满分设置（12-16 用户：选中的人恒满分、算进优秀人数、不参与随机） ──

# 10 题 × 10 分 = 满分 100：优秀线 90、合格线 80。题目分值细，三档分数各自明确——
# 固定满分 100（全对）、随机优秀 90（错 1 题）、合格 80（错 2 题），断言能分清谁走了哪条路
_FINE = [{"question": f"细粒度考点{i}", "answer": "答案", "score": 10} for i in range(1, 11)]
_TEN = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"]
_ALL_RIGHT = "全对，所有题目回答正确"


def test_full_score_people_are_always_full_and_count_as_excellent() -> None:
    """设了满分的人：每次生成都满分全对、不参与随机；优秀人数仍是按比例算出来的那个数。

    10 人缺省优秀 7 人：2 个满分的人占掉 2 个优秀名额，其余 8 人只随机出 5 个优秀、3 个合格——
    满分的人是「算进」优秀人数，不是在优秀人数之外另加。
    """
    for seed in range(8):
        rows = build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=seed, full_score_names=["乙", "癸"])
        by_name = {r["name"]: r for r in rows}
        for name in ("乙", "癸"):
            assert by_name[name]["total_score"] == 100, f"seed={seed}：{name} 应恒满分"
            assert by_name[name]["result_text"] == _ALL_RIGHT
        others = [r["total_score"] for r in rows if r["name"] not in ("乙", "癸")]
        assert others.count(90) == 5, f"seed={seed}：其余人里应随机出 5 个优秀——{others}"
        assert others.count(80) == 3, f"seed={seed}：其余 3 人合格——{others}"


def test_full_score_people_more_than_excellent_quota_leave_no_random_excellent() -> None:
    """满分的人比优秀配额还多：他们全部满分，其余人一个优秀名额都不剩、全部落在合格档。"""
    fixed = _TEN[:8]
    for seed in range(5):
        rows = build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=seed, full_score_names=fixed)
        by_name = {r["name"]: r["total_score"] for r in rows}
        assert all(by_name[n] == 100 for n in fixed), f"seed={seed}"
        assert [by_name[n] for n in _TEN[8:]] == [80, 80], f"seed={seed}：{by_name}"


def test_everyone_selected_for_full_score() -> None:
    """名单上所有人都设了满分：全员满分全对，没有人参与随机。"""
    rows = build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=3, full_score_names=_TEN)
    assert [r["total_score"] for r in rows] == [100] * 10
    assert all(r["result_text"] == _ALL_RIGHT for r in rows)


def test_full_score_names_outside_roster_are_ignored_and_keep_old_output() -> None:
    """只认名单上的人：设了名单外的姓名、或根本没设满分名单，出分与从前完全一致。

    名单刷新后设置里可能留着已不在名单上的人，不能因此报错或改变其他人的分数。
    """
    baseline = build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=5)
    assert build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=5, full_score_names=None) == baseline
    assert build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=5, full_score_names=[]) == baseline
    assert build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=5, full_score_names=["查无此人", " "]) == baseline
    only_valid = build_auto_score_rows(_FINE, _TEN, ASSESSED, seed=5, full_score_names=["乙"])
    assert build_auto_score_rows(
        _FINE, _TEN, ASSESSED, seed=5, full_score_names=["查无此人", "乙", " 乙 "],
    ) == only_valid


def test_full_score_people_never_fall_into_fail_band() -> None:
    """带不合格档的比例：满分的人照样满分，不合格只从其余人里随机产生。"""
    rows = build_auto_score_rows(
        _FINE, _TEN, ASSESSED, seed=11, excellent_ratio=0.3, pass_ratio=0.3, full_score_names=["乙", "癸"],
    )
    by_name = {r["name"]: r["total_score"] for r in rows}
    assert by_name["乙"] == 100 and by_name["癸"] == 100
    others = sorted(by_name[n] for n in _TEN if n not in ("乙", "癸"))
    # 优秀配额 3 人：2 个被满分的人占掉，其余人随机 1 个优秀、3 个合格、4 个不合格
    assert len(others) == 8 and others.count(90) == 1 and others.count(80) == 3
    assert all(score < 80 for score in others if score not in (90, 80)), others


def test_full_score_people_stay_strictly_above_pass_with_coarse_scores() -> None:
    """题目分值很粗（1 题 100 分）落不进区间：满分的人仍是 100，合格档被压到满分以下，不同分。"""
    coarse = [{"question": "单题", "answer": "答案", "score": 100}]
    fixed = ["乙", "癸", "甲"]
    rows = build_auto_score_rows(coarse, _TEN, ASSESSED, seed=9, full_score_names=fixed)
    by_name = {r["name"]: r["total_score"] for r in rows}
    assert all(by_name[n] == 100 for n in fixed)
    # 优秀共 7 人（3 个满分 + 4 个随机优秀，粗分值下只能全对拿 100），其余 3 人必须低于 100
    assert sorted(by_name.values()).count(100) == 7
    assert all(score < 100 for score in by_name.values() if score != 100)


def test_record_sheet_renders_full_score_people_as_all_correct() -> None:
    """记录表纸面：设了满分的人那一行写「全对」、总分是满分，与随机出来的人区分开。"""
    from app.modules.hr.service.qa_record_generator import generate_qa_record

    stored = ensure_stored_score_rows(None, _FINE, _TEN, ASSESSED, seed=4, full_score_names=["丙"])
    assert stored is not None
    buf = generate_qa_record(
        training_content="满分设置培训", training_date=ASSESSED, training_department="质量控制部",
        questions=_FINE, trainee_names=_TEN, scores=stored["rows"],
    )
    parts = _trainee_row(buf.getvalue(), "丙")
    assert parts[1] == _ALL_RIGHT and parts[3].strip() == "100"
    other = _trainee_row(buf.getvalue(), "丁")
    assert other[3].strip() in ("90", "80"), other


def test_stored_block_is_refinalized_when_full_score_setting_changes() -> None:
    """满分名单进了定稿指纹：设置没变沿用同一块；改了名单（换人 / 清空）下一次出记录表重新定稿。

    重新定稿后新设的人是满分、被移出的人不再恒满分，写台账带出的也跟着是新的一份。
    """
    first = ensure_stored_score_rows(None, _FINE, _TEN, ASSESSED, seed=7, full_score_names=["乙"])
    assert first is not None and first["sig"]["full_score_names"] == ["乙"]
    assert ensure_stored_score_rows(first, _FINE, _TEN, ASSESSED, full_score_names=["乙"]) is first

    swapped = ensure_stored_score_rows(first, _FINE, _TEN, ASSESSED, seed=7, full_score_names=["丙"])
    assert swapped is not None and swapped is not first
    assert swapped["sig"]["full_score_names"] == ["丙"]
    swapped_scores = {r["name"]: r["total_score"] for r in swapped["rows"]}
    assert swapped_scores["丙"] == 100 and swapped_scores["乙"] < 100

    cleared = ensure_stored_score_rows(swapped, _FINE, _TEN, ASSESSED, seed=7, full_score_names=[])
    assert cleared is not None and "full_score_names" not in cleared["sig"]
    assert {r["name"]: r["total_score"] for r in cleared["rows"]}["丙"] < 100


def test_block_finalized_before_full_score_setting_is_still_recognized() -> None:
    """满分设置上线前定稿的块（指纹里没有满分名单这一项）：没设满分名单时照样认出来、沿用原分数。

    否则功能一上线，所有已打印的记录表都会在下次导出时被整批重新随机、与已写的台账对不上。
    """
    legacy = ensure_stored_score_rows(None, _FINE, _TEN, ASSESSED, seed=7)
    assert legacy is not None and "full_score_names" not in legacy["sig"]
    assert ensure_stored_score_rows(legacy, _FINE, _TEN, ASSESSED) is legacy
    assert ensure_stored_score_rows(legacy, _FINE, _TEN, ASSESSED, full_score_names=[]) is legacy
    # 设了名单上没有的人 = 没设
    assert ensure_stored_score_rows(legacy, _FINE, _TEN, ASSESSED, full_score_names=["查无此人"]) is legacy


def test_stored_scores_for_follows_current_full_score_setting() -> None:
    """写台账取分时满分设置以当前为准。

    条目自己出的记录表（块里名单就是这批人）：定稿后改了满分名单就不沿用，返回 None 重新定稿；
    合并出纸的块（名单是并集）：别的条目设的满分已经印在纸上，只要求现在设了满分的人块里也是满分。
    """
    own = ensure_stored_score_rows(None, _FINE, _TEN[:4], ASSESSED, seed=7, full_score_names=["乙"])
    assert own is not None
    assert stored_scores_for(own, _FINE, _TEN[:4], full_score_names=["乙"]) is not None
    assert stored_scores_for(own, _FINE, _TEN[:4]) is None  # 满分名单被清空
    assert stored_scores_for(own, _FINE, _TEN[:4], full_score_names=["乙", "丙"]) is None  # 加了人

    merged = ensure_stored_score_rows(None, _FINE, _TEN, ASSESSED, seed=7, full_score_names=["乙", "戊"])
    assert merged is not None
    assert stored_scores_for(merged, _FINE, _TEN[:4], full_score_names=["乙"]) is not None
    assert stored_scores_for(merged, _FINE, _TEN[:4]) is not None  # 合并纸上的满分照纸带出
    assert stored_scores_for(merged, _FINE, _TEN[:4], full_score_names=["丙"]) is None  # 纸上丙不是满分


def test_merge_stored_score_rows_applies_current_full_score_setting() -> None:
    """合并出纸时满分设置以当前为准：各条目按各自的满分名单定过稿，拼出的块记下并集里的满分人。

    定稿之后满分名单改了（当时谁满分与现在对不上）就不拼，由调用方按整份名单重新定稿。
    """
    a = ensure_stored_score_rows(None, _FINE, ["甲", "乙"], ASSESSED, seed=1, full_score_names=["甲"])
    b = ensure_stored_score_rows(None, _FINE, ["丙", "丁"], ASSESSED, seed=2)
    assert a is not None and b is not None
    merged = merge_stored_score_rows([a, b], _FINE, ["甲", "乙", "丙", "丁"], ["甲"])
    assert merged is not None
    assert merged["sig"]["full_score_names"] == ["甲"]
    assert {r["name"]: r["total_score"] for r in merged["rows"]} == {
        **{r["name"]: r["total_score"] for r in a["rows"]},
        **{r["name"]: r["total_score"] for r in b["rows"]},
    }
    assert merge_stored_score_rows([a, b], _FINE, ["甲", "乙", "丙", "丁"]) is None  # 甲的满分被取消
    assert merge_stored_score_rows(
        [a, b], _FINE, ["甲", "乙", "丙", "丁"], ["甲", "丙"],
    ) is None  # 新加的丙在已定的稿里不是满分


# ─── PR #77 评审修复的回归 ───


def test_no_excellent_band_still_builds_rows() -> None:
    """没有优秀档时（excellent_ratio=0）照常出成绩，不报「rows 未定义」。

    业务场景：按比例配置把优秀名额调成 0（全员合格），记录表上每人仍要有分数。
    此前 rows 的初始化被缩进进「有优秀档」的分支里，这个入参直接崩。
    """
    rows = build_auto_score_rows(QUESTIONS, ["甲", "乙"], ASSESSED, excellent_ratio=0)
    assert [r["name"] for r in rows] == ["甲", "乙"]
    # 满分 50：合格线 40、优秀线 45，全员合格 → 每人落在 [40, 44]
    assert all(40 <= r["total_score"] <= 44 for r in rows)


def test_reused_block_refreshes_assessed_date_without_rerolling() -> None:
    """沿用定稿块时考核日期按这一次的刷新，分数不动。

    业务场景：厂级一级培训改了日期再重导——表头是新日期，受训人「考核日期」不能还停在
    第一次出纸那天；分数仍是同一份（定稿的口径），传进来的原块也不被就地改写。
    """
    first = ensure_stored_score_rows(None, QUESTIONS, ["甲", "乙", "丙"], date(2026, 12, 1), seed=7)
    assert first is not None
    later = ensure_stored_score_rows(first, QUESTIONS, ["甲", "乙", "丙"], date(2026, 12, 20), seed=7)
    assert later is not None
    assert [r["total_score"] for r in later["rows"]] == [r["total_score"] for r in first["rows"]]
    assert {r["assessed_date"] for r in later["rows"]} == {"2026-12-20"}
    assert {r["assessed_date"] for r in first["rows"]} == {"2026-12-01"}


def test_merged_block_refreshes_assessed_date() -> None:
    """多条目各自的定稿块拼成一份时，考核日期按这一次合并出纸的日期，分数沿用。"""
    a = ensure_stored_score_rows(None, QUESTIONS, ["甲"], date(2026, 12, 1), seed=1)
    b = ensure_stored_score_rows(None, QUESTIONS, ["乙"], date(2026, 12, 1), seed=2)
    assert a is not None and b is not None

    merged = merge_stored_score_rows([a, b], QUESTIONS, ["甲", "乙"], None, date(2026, 12, 22))

    assert merged is not None
    assert {r["assessed_date"] for r in merged["rows"]} == {"2026-12-22"}
    assert [r["total_score"] for r in merged["rows"]] == [
        a["rows"][0]["total_score"], b["rows"][0]["total_score"],
    ]


def test_stored_scores_follow_merged_paper_questions() -> None:
    """合并出纸的条目单独写台账：纸面题目是各登记记录题目的并集，这条登记的题目没变就照纸带出。

    业务场景：两条不同 SOP 的二级表条目合并生成过一套材料，之后给其中一条单独写台账——
    这条登记只查得到自己那几道题，按逐题相等来比永远对不上，会被整份重新随机，
    台账成绩就和纸面不是一份了。合并块顶层记着每条条目出纸时各自登记的 SOP 编号（sources）：
    编号没变且这条登记现在的题目都在纸上才沿用；编号变了、题库里改了题、不是这次合并的条目
    都重新定稿。
    """
    own = QUESTIONS[:3]
    paper_questions = QUESTIONS + [
        {"file_no": "SOP-QA-006", "question": "别的 SOP 的题", "answer": "答案", "score": 10},
    ]
    merged = ensure_stored_score_rows(None, paper_questions, ["甲", "乙", "丙"], ASSESSED, seed=5)
    assert merged is not None
    merged = {**merged, "sources": {"条目A": ["SOP-QA-005"], "条目B": ["SOP-QA-006"]}}
    on_paper = {r["name"]: r["total_score"] for r in merged["rows"]}

    follows = stored_scores_for(
        merged, own, ["甲", "乙"], source_key="条目A", source_file_nos=["SOP-QA-005"],
    )
    assert follows == {n: on_paper[n] for n in ("甲", "乙")}
    # 这条登记的 SOP 编号变了（增删 SOP）
    assert stored_scores_for(
        merged, own, ["甲"], source_key="条目A", source_file_nos=["SOP-QA-005", "SOP-QA-007"],
    ) is None
    # 题库里这条登记多了一道纸上没有的题
    extra = own + [{"file_no": "SOP-QA-005", "question": "新加的题", "answer": "答案", "score": 10}]
    assert stored_scores_for(
        merged, extra, ["甲"], source_key="条目A", source_file_nos=["SOP-QA-005"],
    ) is None
    # 不是这次合并出纸的条目（块里没有它的来源记录）
    assert stored_scores_for(
        merged, own, ["甲"], source_key="条目Z", source_file_nos=["SOP-QA-005"],
    ) is None
    # 不带来源信息按老口径比：题目对不上 → 重新定稿
    assert stored_scores_for(merged, own, ["甲"]) is None


class _CapturedResult:
    """假 session 的执行结果：只回预设的行，并记下发出去的语句。"""

    def __init__(self, rows: list[object], scalar: object = None) -> None:
        self._rows = rows
        self._scalar = scalar

    def scalar_one_or_none(self) -> object:
        return self._scalar

    def all(self) -> list[object]:
        return self._rows


class _CapturingSession:
    def __init__(self, result: _CapturedResult) -> None:
        self.result = result
        self.statements: list[object] = []

    async def execute(self, statement: object) -> _CapturedResult:
        self.statements.append(statement)
        return self.result


def _sql(statement: object) -> str:
    """把 Select 编译成 PostgreSQL 方言的 SQL 文本（参数占位不影响看 FOR UPDATE / ORDER BY）。"""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.sql.elements import ClauseElement

    assert isinstance(statement, ClauseElement)
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


@pytest.mark.asyncio
async def test_lock_helpers_lock_rows_for_update() -> None:
    """定稿前加的行锁确实落在 SQL 上：单行版 FOR UPDATE 并带回库里的现值；多行版按主键排序再加锁。

    业务场景：两人同时首次导出同一场，靠这把行锁让后到的等先来的提交；多行（二级表条目
    合并出纸）不按固定顺序加锁，两个人勾选顺序不同会互相等死锁。
    """
    from app.modules.hr.models import QaScoreBlock
    from app.modules.hr.service.qa_auto_scores import lock_score_row, lock_score_rows

    stored = {"sig": {"questions": [], "names": ["甲"]}, "rows": [{"name": "甲", "total_score": 50}]}
    single = _CapturingSession(_CapturedResult([], scalar=stored))
    assert await lock_score_row(
        single, QaScoreBlock.id == uuid4(), QaScoreBlock.score_rows,  # type: ignore[arg-type]
    ) == stored
    sql = _sql(single.statements[0])
    assert sql.startswith("SELECT hr.qa_score_blocks.score_rows") and sql.endswith("FOR UPDATE")

    multi = _CapturingSession(_CapturedResult([(uuid4(), stored), (uuid4(), None)]))
    locked = await lock_score_rows(  # type: ignore[arg-type]
        multi, QaScoreBlock.id.in_([uuid4(), uuid4()]), QaScoreBlock.id, QaScoreBlock.score_rows,
    )
    assert len(locked) == 2 and None in locked.values() and stored in locked.values()
    sql = _sql(multi.statements[0])
    assert "ORDER BY hr.qa_score_blocks.id FOR UPDATE" in sql
    # 空值一律规整成 None（调用方按「还没定稿」处理）
    assert await lock_score_row(  # type: ignore[arg-type]
        _CapturingSession(_CapturedResult([], scalar=None)), QaScoreBlock.id == uuid4(),
        QaScoreBlock.score_rows,
    ) is None


@pytest.mark.asyncio
async def test_lock_score_row_serializes_concurrent_first_finalize() -> None:
    """两个人同时首次导出同一场：后到的在行锁上等先来的提交，读到的已是定稿的那一份。

    业务场景：定稿是「读空 → 随机 → 写回、请求结束提交」。不加锁两个人各随机一份、
    后提交的覆盖，两个人手里的纸面分数不一样。
    做法：独立会话造一行已提交的成绩块（测完物理删除，不在共享库留数据）；会话 A 锁住它、
    写入定稿块但不提交，会话 B 这时的加锁读取必须等着；A 提交后 B 读到的就是 A 写的那份。
    """
    import asyncio

    from sqlalchemy import delete, update

    from app.modules.hr.models import QaScoreBlock
    from app.modules.hr.service.qa_auto_scores import lock_score_row
    from tests.conftest import _test_session_factory

    block = {"sig": {"questions": [], "names": ["甲"]}, "rows": [{"name": "甲", "total_score": 50}]}
    async with _test_session_factory() as setup:
        row = QaScoreBlock(block_key=uuid4().hex, score_rows={}, training_content="行锁回归")
        setup.add(row)
        await setup.flush()
        row_id = row.id
        await setup.commit()
    try:
        async with _test_session_factory() as first, _test_session_factory() as second:
            # A：首次定稿——锁行、读到空、写回定稿块（事务未提交）
            assert await lock_score_row(first, QaScoreBlock.id == row_id, QaScoreBlock.score_rows) == {}
            await first.execute(
                update(QaScoreBlock).where(QaScoreBlock.id == row_id).values(score_rows=block)
            )
            await first.flush()
            # B：同时首次定稿，加锁读取必须等 A
            rival = asyncio.create_task(
                lock_score_row(second, QaScoreBlock.id == row_id, QaScoreBlock.score_rows)
            )
            await asyncio.sleep(0.3)
            assert not rival.done(), "A 提交之前 B 不该拿到行锁"
            await first.commit()
            assert await asyncio.wait_for(rival, timeout=5) == block
            await second.rollback()
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(delete(QaScoreBlock).where(QaScoreBlock.id == row_id))
            await cleanup.commit()


# ─── review 9/11：x.5 分值（满分固定 100 按题数平均）的算分与印表回归 ───

HALF_QUESTIONS = [
    {"file_no": "SOP-X5", "question": f"第{i}题考点", "answer": "答案", "score": 12.5}
    for i in range(1, 9)  # 8 题 × 12.5 = 满分 100（200 能被题数整除）
]


def test_x5_scores_sum_to_100_and_auto_rows_have_no_dot_zero() -> None:
    """8 题 × 12.5：满分 100、自动赋分总分只可能是整数或 x.5，印表文本不带 .0 尾巴。"""
    from app.modules.hr.service.assessment_questions import (
        format_score,
        score_number,
        total_score,
    )

    assert total_score(HALF_QUESTIONS) == 100.0
    assert score_number("12.5") == 12.5
    assert score_number(12) == 12
    assert format_score(95.0) == "95"       # Float 改造后的整数分值不再印成 95.0
    assert format_score(87.5) == "87.5"
    assert format_score(100.0) == "100"
    assert format_score(0) == "" and format_score(None) == ""

    rows = build_auto_score_rows(HALF_QUESTIONS, ["甲", "乙", "丙", "丁"], ASSESSED, seed=3)
    assert rows
    for row in rows:
        text = format_score(row["total_score"])
        assert text, f"总分应有值：{row}"
        assert ".0" not in text, f"总分印表不应带 .0 尾巴：{row['total_score']}"
    assert len({row["total_score"] for row in rows}) >= 2  # 成绩有区分度


def test_qa_record_with_float_scores_prints_plain_integers() -> None:
    """库里 Float 总分（95.0 / 87.5）印到问答实操记录表：整数不带小数点、x.5 保留。"""
    from app.modules.hr.service.qa_record_generator import generate_qa_record

    buf = generate_qa_record(
        training_content="GMPs 培训", training_date=ASSESSED,
        training_department="质量控制部（QC部）", questions=QUESTIONS,
        trainee_names=["沈娜", "何恩翔"],
        scores=[
            {"name": "沈娜", "total_score": 95.0, "result_text": "全对", "assessed_date": ASSESSED},
            {"name": "何恩翔", "total_score": 87.5, "result_text": "第2题错误", "assessed_date": ASSESSED},
        ],
    )
    assert _trainee_row(buf.getvalue(), "沈娜")[3].strip() == "95"
    assert _trainee_row(buf.getvalue(), "何恩翔")[3].strip() == "87.5"

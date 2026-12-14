"""问答实操记录表导出时自动生成「得分情况」（12-10 用户拍板：导出即随机生成，不再留空手写）。

业务背景：厂级培训一级/二级材料、SOP 全套材料、培训通知页直出导出这四条链路出的
问答实操记录表，得分情况/考核日期/总分原来一律留空现场手写；用户要导出即带成绩。
口径与考核矩阵的「随机生成成绩」一致：优秀线/合格线按满分比例取（90%/80%），缺省
优秀 70%、合格 30%（优秀人数多于合格人数）、不产生不合格，答题结果按错题写明。
没有题目时不出分（考题区本来就是空白行手写），考核矩阵录成绩的导出路径不受影响。
"""

from datetime import date
from io import BytesIO

from docx import Document

from app.modules.hr.service.qa_auto_scores import (
    build_auto_score_rows,
    normalize_score_lines,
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
    """
    for row in Document(BytesIO(doc_bytes)).tables[0].rows:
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
    """同 seed 出同一套分数（测试可复现；真实导出用系统随机，重新导出会重新随机）。"""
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

"""年度培训总结一键生成的业务测试：切片枚举、场次分组、口径折算、生成器与导出编排。

口径（用户 2026-12-25 拍板）：
- 部门总结只算部门自行组织的培训（factory_l2 + sop_training + manual）；
- SOP 只计入正文数字、不进附件明细；
- 多品种部门按品种切分 + 通用人员单独一份。
"""

import io
import zipfile
from datetime import date
from types import SimpleNamespace

import pytest
from docx import Document
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.service import annual_training_summary as svc
from app.platform.identity.models import User


def _ledger_row(
    number: str,
    day: date,
    subject: str,
    source_type: str,
    source_id: str | None = None,
    department: str = "总结测试一部",
    variety: str | None = "——",
    concurrent_variety: str | None = None,
    method: str | None = "面授",
    duration: float | None = None,
    result: str | None = None,
) -> SimpleNamespace:
    """模拟台账 join 名单后的查询行（字段名与 service 的 select 列一致）。"""
    return SimpleNamespace(
        employee_number=number,
        training_date=day,
        training_subject=subject,
        training_method=method,
        duration_hours=duration,
        assessment_result=result,
        source_type=source_type,
        source_id=source_id,
        department=department,
        variety=variety,
        concurrent_variety=concurrent_variety,
    )


def _profile(
    number: str, department: str, variety: str | None,
    concurrent_variety: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        employee_number=number, department=department, variety=variety,
        concurrent_variety=concurrent_variety,
    )


def _all_scope(user: User) -> HrAccessContext:
    return HrAccessContext(
        user=user,
        data_scope="all",
        department=None,
        employee_number=user.employee_no,
    )


# ── 切片枚举 ──


def test_resolve_scopes_splits_by_variety(test_user: User) -> None:
    """多品种部门按品种切分 + 通用人员单独一份；无品种部门整部门一份。"""
    profiles = [
        _profile("E1", "总结测试一部", "万古"),
        _profile("E2", "总结测试一部", "替考一期"),
        _profile("E3", "总结测试一部", "——"),
        _profile("E4", "总结测试一部", None),
        _profile("E5", "质量保证部（QA部）", "——"),
    ]
    scopes = svc._resolve_scopes(_all_scope(test_user), None, profiles)
    names = [s.scope_name for s in scopes]
    assert names == [
        "质量保证部（QA部）",
        "总结测试一部·万古",
        "总结测试一部·替考一期",
        "总结测试一部·通用",
    ], names
    # QA 排在提炼一部前面：按培训部门顺序（QA 在前）
    assert scopes[0].variety is None


def test_resolve_scopes_respects_variety_limit(test_user: User) -> None:
    """品种限定账号（visible_employee_numbers 只含某品种工号）只出该品种切片。"""
    profiles = [
        _profile("E1", "总结测试一部", "万古"),
        _profile("E2", "总结测试一部", "替考一期"),
        _profile("E3", "总结测试一部", "——"),
    ]
    scope = HrAccessContext(
        user=test_user,
        data_scope="department",
        department="总结测试一部",
        employee_number=test_user.employee_no,
        scoped_departments=frozenset({"总结测试一部"}),
        visible_employee_numbers=frozenset({"E1"}),
    )
    scopes = svc._resolve_scopes(scope, None, profiles)
    assert [s.scope_name for s in scopes] == ["总结测试一部·万古"]


def test_resolve_scopes_single_department_filter(test_user: User) -> None:
    """department 参数只保留该部门的切片。"""
    profiles = [
        _profile("E1", "总结测试一部", "万古"),
        _profile("E5", "质量保证部（QA部）", "——"),
    ]
    scopes = svc._resolve_scopes(_all_scope(test_user), "总结测试一部", profiles)
    assert [s.scope_name for s in scopes] == ["总结测试一部·万古"]


def test_resolve_scopes_counts_concurrent_and_multi_variety(test_user: User) -> None:
    """review 4 回归：兼任品种（concurrent_variety）与多值品种（顿号）都各自成切片——
    一个人可以落进多个品种切片，不再漏算或并成「甲、乙」一个切片。"""
    profiles = [
        _profile("E1", "总结测试一部", "万古", concurrent_variety="替考一期"),
        _profile("E2", "总结测试一部", "万古、替考一期"),
        _profile("E3", "总结测试一部", "——"),
    ]
    scopes = svc._resolve_scopes(_all_scope(test_user), None, profiles)
    assert [s.scope_name for s in scopes] == [
        "总结测试一部·万古",
        "总结测试一部·替考一期",
        "总结测试一部·通用",
    ], [s.scope_name for s in scopes]


def test_row_in_slice_matches_person_varieties() -> None:
    """review 4 回归：台账行按 person_varieties 落切片——兼任/多值品种的行同时落在多个品种切片。"""
    row = _ledger_row(
        "E1", date(2026, 6, 1), "某SOP", "sop_training",
        variety="万古", concurrent_variety="替考一期",
    )
    wan_gu = svc.SummarySlice("总结测试一部", "万古", "总结测试一部·万古")
    ti_kao = svc.SummarySlice("总结测试一部", "替考一期", "总结测试一部·替考一期")
    general = svc.SummarySlice("总结测试一部", "通用", "总结测试一部·通用")
    whole = svc.SummarySlice("总结测试一部", None, "总结测试一部")
    assert svc._row_in_slice(row, wan_gu) and svc._row_in_slice(row, ti_kao)
    assert not svc._row_in_slice(row, general) and svc._row_in_slice(row, whole)
    plain = _ledger_row("E2", date(2026, 6, 1), "某SOP", "sop_training", variety="——")
    assert svc._row_in_slice(plain, general) and not svc._row_in_slice(plain, wan_gu)


def test_attribute_named_profiles_assigns_to_naming_dept() -> None:
    """review 5 回归：指定人员（体现部门在别处）按点名 TA 的授权部门归口；
    本部门在池内且被点名的，两边都归（与 _department_roster 同一语义）。"""
    profiles = [
        _profile("E9", "别处部门", "——"),
        _profile("E10", "总结测试一部", "——"),
    ]
    attributed = svc._attribute_named_profiles(
        profiles, {"E9": ["总结测试一部"], "E10": ["质量保证部（QA部）"]},
        ["总结测试一部", "质量保证部（QA部）"],
    )
    got = {(p.employee_number, p.department) for p in attributed}
    assert got == {
        ("E9", "总结测试一部"),
        ("E10", "总结测试一部"),
        ("E10", "质量保证部（QA部）"),
    }, got


def test_attribute_named_ledger_rows_assigns_to_naming_dept() -> None:
    """review 5 回归：台账行同样按授权部门归口——指定人员的行补归到点名 TA 的部门，
    切片分组不漏行；体现部门不在目标池的只归点名部门。"""
    rows = [
        _ledger_row("E9", date(2026, 6, 1), "某SOP", "sop_training", department="别处部门"),
    ]
    attributed = svc._attribute_named_ledger_rows(
        rows, {"E9": ["总结测试一部"]}, ["总结测试一部"],
    )
    assert len(attributed) == 1
    assert attributed[0].employee_number == "E9"
    assert attributed[0].department == "总结测试一部"
    assert attributed[0].training_subject == "某SOP"


# ── 场次分组与附件行 ──


def test_group_sessions_by_source_then_adhoc() -> None:
    """有 source_id 按 (来源, id) 分组；manual 无 id 按主题+年月算一场
    （对齐样例「新员工上岗前培训每月1场」口径，同月连续两天算一场）。"""
    rows = [
        _ledger_row("E1", date(2026, 8, 3), "GMP 转训", "factory_l2", "R1"),
        _ledger_row("E2", date(2026, 8, 5), "GMP 转训", "factory_l2", "R1"),
        _ledger_row("E3", date(2026, 7, 1), "外出培训", "manual", None),
        _ledger_row("E4", date(2026, 7, 1), "外出培训", "manual", None),
        _ledger_row("E5", date(2026, 7, 2), "外出培训", "manual", None),
        _ledger_row("E6", date(2026, 8, 1), "外出培训", "manual", None),
    ]
    sessions = svc._group_sessions(rows)
    assert len(sessions) == 3, [s.subject for s in sessions]
    gmp = [s for s in sessions if s.subject == "GMP 转训"]
    away = [s for s in sessions if s.subject == "外出培训"]
    assert len(gmp) == 1
    assert len(gmp[0].rows) == 2  # 同 source_id 跨两天 = 一场
    assert len(away) == 2  # 7 月场（3 人）+ 8 月场（1 人）
    assert [len(s.rows) for s in away] == [3, 1]
    # 排序按场内最早日期（外出 7 月场在前）
    assert sessions[0].subject == "外出培训"
    assert sessions[0].first.training_date == date(2026, 7, 1)


def test_attachment_rows_exclude_sop() -> None:
    """SOP 场次不进附件表1（只计入正文数字）；二级转训与 manual 进表。"""
    rows = [
        _ledger_row(
            "E1", date(2026, 8, 3), "GMP 转训", "factory_l2", "R1", result="92"
        ),
        _ledger_row(
            "E2", date(2026, 8, 3), "GMP 转训", "factory_l2", "R1", result="85"
        ),
        _ledger_row("E3", date(2026, 6, 1), "SOP 某文件", "sop_training", "S1"),
        _ledger_row("E4", date(2026, 7, 1), "外出培训", "manual", None),
    ]
    sessions = svc._group_sessions(rows)
    table_rows = svc._attachment_session_rows(sessions, {})
    assert [r["培训名称"] for r in table_rows] == ["外出培训", "GMP 转训"]
    gmp = table_rows[1]
    assert gmp["培训对象"] == "2人"
    assert gmp["培训效果"] == "1人优秀，1人合格，0人不合格"
    assert gmp["完成时间"] == "2026.08.03"
    assert gmp["考核方式"] == "——"  # 没传考核方式映射


def test_attachment_session_method_from_l2_lookup() -> None:
    """二级转训场次的考核方式取批次映射（按 source_id 查）。"""
    rows = [
        _ledger_row("E1", date(2026, 8, 3), "GMP 转训", "factory_l2", "R1"),
    ]
    sessions = svc._group_sessions(rows)
    table_rows = svc._attachment_session_rows(sessions, {"R1": "笔试"})
    assert table_rows[0]["考核方式"] == "笔试"


def test_effect_text_folds_scores_and_grades() -> None:
    """成绩折算：≥90 优秀、80-89 合格、<80 不合格；等级文字按固定分值。"""
    text = svc._effect_text(["92", "85", "79", "优秀", "合格", "不合格", None, ""])
    assert text == "2人优秀，2人合格，2人不合格"
    assert svc._effect_text([None, "", "  "]) == "——"


def test_date_range_formats() -> None:
    """日期区间格式：单日全格式、两日同年缩写、跨年多日顿号枚举。"""
    assert svc._format_date_range([date(2026, 8, 3)]) == "2026.08.03"
    assert (
        svc._format_date_range([date(2026, 8, 15), date(2026, 8, 3)])
        == "2026.08.03-08.15"
    )
    assert (
        svc._format_date_range([date(2026, 8, 3), date(2027, 1, 5)])
        == "2026.08.03、2027.01.05"
    )
    assert (
        svc._format_date_range([date(2026, 8, 3), date(2026, 8, 5), date(2026, 8, 9)])
        == "2026.08.03、2026.08.05、2026.08.09"
    )


def test_qualified_rate_text() -> None:
    """合格率：有成绩记录中 ≥80 占比；没有成绩写「——」。"""
    rows = [
        SimpleNamespace(assessment_result="90"),
        SimpleNamespace(assessment_result="80"),
        SimpleNamespace(assessment_result="70"),
        SimpleNamespace(assessment_result=None),
        SimpleNamespace(assessment_result="合格"),
    ]
    assert svc._qualified_rate_text(rows) == "75%"
    assert svc._qualified_rate_text([SimpleNamespace(assessment_result=None)]) == "——"


# ── 对比表与完成率 ──


def test_comparison_rows_pairs_two_years() -> None:
    """两年配对：本年新增写「是」；两年都有且内容一致写「——」；仅上年也出上年行。"""
    year, prev = 2026, 2025

    def _session(day, subject, source_type="factory_l2", source_id="X"):
        rows = [_ledger_row("E1", day, subject, source_type, source_id)]
        return svc._group_sessions(rows)[0]

    sessions = {
        prev: [_session(date(2025, 5, 1), "GMP 转训", source_id="P1")],
        year: [
            _session(date(2026, 5, 1), "GMP 转训", source_id="C1"),
            _session(date(2026, 6, 1), "兽药法规", source_id="C2"),
        ],
    }
    plan_items = {
        prev: [
            AnnualTrainingPlanItem(
                content_and_textbook="GMP 转训", target_audience="全厂员工"
            )
        ],
        year: [
            AnnualTrainingPlanItem(
                content_and_textbook="GMP 转训", target_audience="全厂员工"
            )
        ],
    }
    rows = svc._comparison_rows(year, prev, sessions, plan_items)
    by_pair = {(r["对比培训名称"], r["年度"]): r for r in rows}
    gmp_cur = by_pair[("GMP 转训", "2026")]
    gmp_prev = by_pair[("GMP 转训", "2025")]
    # 计划明细命中：对象列用明细的培训对象，两年一致 → 不算调整
    assert gmp_cur["对比培训对象"] == "全厂员工"
    assert gmp_cur["是否调整"] == "——"
    assert gmp_prev["是否调整"] == "——"
    # 兽药法规仅本年 → 新增「是」
    assert by_pair[("兽药法规", "2026")]["是否调整"] == "是"


def test_comparison_rows_missing_prev_year() -> None:
    """系统没有上年数据时：对比表只有本年行（新增口径）。"""
    rows = svc._comparison_rows(2026, 2025, {}, {})
    assert rows == []
    sessions = {
        2026: svc._group_sessions(
            [_ledger_row("E1", date(2026, 6, 1), "兽药法规", "manual", None)]
        ),
        2025: [],
    }
    rows = svc._comparison_rows(2026, 2025, sessions, {})
    assert len(rows) == 1
    assert rows[0]["年度"] == "2026"
    assert rows[0]["是否调整"] == "是"
    assert rows[0]["培训内容"] == "兽药法规"


def test_comparison_rows_no_duplicate_for_prefixed_items() -> None:
    """带「分类——」前缀的计划明细每年只出一行（回归：多候选键曾致同主题重复行），
    且能与无前缀的台账场次配成对、内容列用明细文本。"""
    sessions = {
        2026: svc._group_sessions(
            [_ledger_row("E1", date(2026, 6, 1), "药品相关法律法规", "manual", None)]
        ),
        2025: [],
    }
    plan_items = {
        2026: [
            AnnualTrainingPlanItem(
                content_and_textbook="专业基础——药品相关法律法规",
                target_audience="全厂员工",
            )
        ],
        2025: [],
    }
    rows = svc._comparison_rows(2026, 2025, sessions, plan_items)
    assert len(rows) == 1, rows  # 一个主题一行，不重复
    assert rows[0]["对比培训名称"] == "药品相关法律法规"  # 场次主题优先展示
    assert rows[0]["培训内容"] == "专业基础——药品相关法律法规"
    assert rows[0]["对比培训对象"] == "全厂员工"


def test_completion_rate_text() -> None:
    """完成率 = 计划明细主题去重后完成占比（同主题任一桶完成即算完成）；
    没有部门计划写「——」。"""
    items = [
        AnnualTrainingPlanItem(content_and_textbook="GMP", tracking_status="未完成"),
        AnnualTrainingPlanItem(content_and_textbook="GMP", tracking_status="完成"),
        AnnualTrainingPlanItem(content_and_textbook="兽药", tracking_status="未完成"),
    ]
    assert svc._completion_rate_text(items) == "50%"
    assert svc._completion_rate_text([]) == "——"


def test_avg_hours_text_requires_full_durations() -> None:
    """平均时长：台账课时全有值才计算（按参训人数折算），有缺失写「——」。"""
    rows = [
        SimpleNamespace(duration_hours=4.0),
        SimpleNamespace(duration_hours=6.0),
    ]
    assert svc._avg_hours_text(rows, 2) == "5"
    rows_partial = [
        SimpleNamespace(duration_hours=4.0),
        SimpleNamespace(duration_hours=None),
    ]
    assert svc._avg_hours_text(rows_partial, 2) == "——"


# ── 生成器 ──


def test_generator_main_replaces_markers() -> None:
    """正文生成：全部标记替换成数据、导出文件不残留 {xxx} 字面量。"""
    from app.modules.hr.service.annual_training_summary_generator import (
        generate_annual_summary_main_sync,
    )

    data = {
        "year": 2026,
        "prev_year": 2025,
        "next_year": 2027,
        "scope_name": "总结测试一部·万古",
        "total_sessions": 30,
        "l2_sessions": 1,
        "sop_sessions": 28,
        "dept_sessions": 1,
        "attendee_rows": 34,
        "avg_hours": "——",
        "completion_rate": "——",
        "qualified_rate": "100%",
    }
    buf = generate_annual_summary_main_sync(data)
    doc = Document(buf)
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "2026 年度培训总结报告（总结测试一部·万古）" in text
    assert "共开展培训30场" in text
    assert "SOP培训28场" in text
    assert "参训合计34人次" in text
    assert "2027年提升计划" in text
    assert "{" not in text


def test_generator_attachment_empty_rows_keeps_header() -> None:
    """附件生成：没有数据时移除模板行、仅保留表头（不报错、结构完整）。"""
    from app.modules.hr.service.annual_training_summary_generator import (
        generate_annual_summary_attachment_sync,
    )

    buf = generate_annual_summary_attachment_sync(
        {"year": 2026, "prev_year": 2025, "sessions": [], "comparisons": []}
    )
    doc = Document(buf)
    assert len(doc.tables[0].rows) == 1  # 只剩表头
    assert len(doc.tables[1].rows) == 1
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "{#培训}" not in text


def test_generator_attachment_fills_rows() -> None:
    """附件生成：明细行按数据克隆填充，循环标记清零。"""
    from app.modules.hr.service.annual_training_summary_generator import (
        generate_annual_summary_attachment_sync,
    )

    data = {
        "year": 2026,
        "prev_year": 2025,
        "sessions": [
            {
                "培训名称": "GMP 转训",
                "计划完成": "8月",
                "完成时间": "2026.08.03-08.05",
                "培训对象": "9人",
                "培训方式": "面授",
                "考核方式": "笔试",
                "培训效果": "7人优秀，2人合格，0人不合格",
                "缺席复训": "——",
            }
        ],
        "comparisons": [
            {
                "对比培训名称": "GMP 转训",
                "年度": "2026",
                "培训内容": "GMP 旧教材",
                "对比培训对象": "全厂员工",
                "是否调整": "是",
                "调整原因": "——",
            }
        ],
    }
    buf = generate_annual_summary_attachment_sync(data)
    doc = Document(buf)
    table1 = doc.tables[0]
    assert len(table1.rows) == 2  # 表头 + 1 行
    assert table1.rows[1].cells[0].text == "GMP 转训"
    assert table1.rows[1].cells[5].text == "笔试"
    table2 = doc.tables[1]
    assert len(table2.rows) == 2
    assert table2.rows[1].cells[4].text == "是"


# ── 导出编排（数据库集成） ──


async def _seed_variety_department(db: AsyncSession) -> None:
    """写一个多品种部门：万古 / 替考一期 / 通用各两人，含二级转训、SOP、manual 台账。"""

    def _person(number: str, name: str, variety: str) -> TrainingRosterProfile:
        return TrainingRosterProfile(
            employee_number=number,
            name=name,
            department="总结测试一部",
            position="操作工",
            status="在职",
            work_status="在岗",
            variety=variety,
        )

    roster = [
        _person("V001", "万古一", "万古"),
        _person("V002", "万古二", "万古"),
        _person("V003", "替考一", "替考一期"),
        _person("V004", "替考二", "替考一期"),
        _person("V005", "通用一", "——"),
    ]
    db.add_all(roster)

    batch = FactoryTrainingBatch(
        year=2026,
        subject="GMP 年度转训",
        initiator_department="QA",
        status="已完成",
        assessment_method="笔试",
    )
    db.add(batch)
    await db.flush()

    record = FactoryTrainingDeptRecord(
        batch_id=str(batch.id),
        department="总结测试一部",
        trainer_name="钟华丹",
        training_date=date(2026, 8, 3),
        status="已完成",
    )
    db.add(record)
    await db.flush()

    ledgers = [
        # 二级转训：万古 2 人 + 替考 1 人（同一 source_id = 同一场）
        TrainingLedger(
            employee_number="V001",
            training_date=date(2026, 8, 3),
            training_subject="GMP 年度转训",
            source_type="factory_l2",
            source_id=str(record.id),
            training_method="面授",
            assessment_result="92",
        ),
        TrainingLedger(
            employee_number="V002",
            training_date=date(2026, 8, 3),
            training_subject="GMP 年度转训",
            source_type="factory_l2",
            source_id=str(record.id),
            training_method="面授",
            assessment_result="85",
        ),
        TrainingLedger(
            employee_number="V003",
            training_date=date(2026, 8, 3),
            training_subject="GMP 年度转训",
            source_type="factory_l2",
            source_id=str(record.id),
            training_method="面授",
            assessment_result=None,
        ),
        # SOP：万古 1 人（只计数字，不进附件）
        TrainingLedger(
            employee_number="V001",
            training_date=date(2026, 6, 10),
            training_subject="SOP-X001 操作规程",
            source_type="sop_training",
            source_id="entry-1",
            training_method="自学",
        ),
        # manual：通用 1 人
        TrainingLedger(
            employee_number="V005",
            training_date=date(2026, 7, 1),
            training_subject="外出安全学习",
            source_type="manual",
            training_method="面授",
        ),
        # 上一年数据（对比表用）
        TrainingLedger(
            employee_number="V001",
            training_date=date(2025, 5, 20),
            training_subject="GMP 年度转训",
            source_type="manual",
            training_method="自学",
        ),
    ]
    db.add_all(ledgers)
    await db.flush()


@pytest.mark.asyncio
async def test_export_zip_contents(db_session: AsyncSession, test_user: User) -> None:
    """集成：多品种部门导出 = 品种×2 + 通用 共 3 份（正文+附件 6 个 docx），
    万古切片数字正确（二级 1 场、SOP 1 场）、附件表1 不含 SOP、考核方式回查到批次。"""
    await _seed_variety_department(db_session)

    buffer, filename = await svc.export_annual_training_summaries(
        db_session, _all_scope(test_user), 2026, "总结测试一部"
    )
    assert filename.startswith("2026年度培训总结_总结测试一部_")

    with zipfile.ZipFile(buffer) as archive:
        names = archive.namelist()
        assert len(names) == 6, names
        assert "2026年度培训总结-总结测试一部·万古.docx" in names
        assert "2026年度培训总结附件-总结测试一部·通用.docx" in names

        def _read_doc(name: str) -> Document:
            return Document(io.BytesIO(archive.read(name)))

        # 万古正文：总 2 场（二级 1 + SOP 1），参训 3 人次（V001 两行 + V002 一行）
        main_doc = _read_doc("2026年度培训总结-总结测试一部·万古.docx")
        main_text = "\n".join(p.text for p in main_doc.paragraphs)
        assert (
            "共开展培训2场（其中二级转训1场、SOP培训1场、部门自行组织0场）" in main_text
        )
        assert "参训合计3人次" in main_text
        assert "{" not in main_text

        # 万古附件：表1 只有 GMP 一行（SOP 不进表），考核方式回查批次为「笔试」
        att_doc = _read_doc("2026年度培训总结附件-总结测试一部·万古.docx")
        table1 = att_doc.tables[0]
        assert len(table1.rows) == 2
        assert table1.rows[1].cells[0].text == "GMP 年度转训"
        assert table1.rows[1].cells[5].text == "笔试"
        assert table1.rows[1].cells[6].text == "1人优秀，1人合格，0人不合格"

        # 对比表：2025 manual 行 + 2026 二级转训行成对；两年主题一致且没有计划明细
        # 说明内容变化 → 均写「——」（是否调整/原因留手工补）
        table2 = att_doc.tables[1]
        pairs = [
            (r.cells[0].text, r.cells[1].text, r.cells[4].text) for r in table2.rows[1:]
        ]
        assert ("GMP 年度转训", "2025", "——") in pairs
        assert ("GMP 年度转训", "2026", "——") in pairs


@pytest.mark.asyncio
async def test_export_restricted_to_scoped_departments(
    db_session: AsyncSession, test_user: User
) -> None:
    """受限账号只出授权部门的切片；越权部门参数返回 403。"""
    await _seed_variety_department(db_session)
    db_session.add(
        TrainingRosterProfile(
            employee_number="Q001",
            name="QA一人",
            department="质量保证部（QA部）",
            position="QA专员",
            status="在职",
            work_status="在岗",
            variety="——",
        )
    )
    await db_session.flush()

    scoped = HrAccessContext(
        user=test_user,
        data_scope="department",
        department="总结测试一部",
        employee_number=test_user.employee_no,
        scoped_departments=frozenset({"总结测试一部"}),
    )
    buffer, _ = await svc.export_annual_training_summaries(db_session, scoped, 2026)
    with zipfile.ZipFile(buffer) as archive:
        names = archive.namelist()
        assert names, "受限范围应生成授权部门文件"
        assert all("总结测试一部" in n for n in names), names

    with pytest.raises(Exception) as exc_info:
        await svc.export_annual_training_summaries(
            db_session, scoped, 2026, "质量保证部（QA部）"
        )
    assert getattr(exc_info.value, "status_code", None) == 403


@pytest.mark.asyncio
async def test_export_no_scoped_departments_rejected(
    db_session: AsyncSession, test_user: User
) -> None:
    """受限账号没有任何授权部门：明确 400，不生成空包。"""
    scoped = HrAccessContext(
        user=test_user,
        data_scope="department",
        department=None,
        employee_number=test_user.employee_no,
        scoped_departments=frozenset(),
    )
    with pytest.raises(Exception) as exc_info:
        await svc.export_annual_training_summaries(db_session, scoped, 2026)
    assert getattr(exc_info.value, "status_code", None) == 400


@pytest.mark.asyncio
async def test_completion_rate_from_department_plan(
    db_session: AsyncSession, test_user: User
) -> None:
    """完成率取该部门该年年度计划明细的完成占比；计划数据不影响其它部门。"""
    await _seed_variety_department(db_session)
    plan = AnnualTrainingPlan(year=2026, department="总结测试一部", status="已确认")
    db_session.add(plan)
    await db_session.flush()
    db_session.add_all(
        [
            AnnualTrainingPlanItem(
                plan_id=plan.id,
                content_and_textbook="GMP 年度转训",
                tracking_status="完成",
            ),
            AnnualTrainingPlanItem(
                plan_id=plan.id,
                content_and_textbook="兽药法规",
                tracking_status="未完成",
            ),
        ]
    )
    await db_session.flush()

    buffer, _ = await svc.export_annual_training_summaries(
        db_session, _all_scope(test_user), 2026, "总结测试一部"
    )
    with zipfile.ZipFile(buffer) as archive:
        main_doc = Document(
            io.BytesIO(archive.read("2026年度培训总结-总结测试一部·万古.docx"))
        )
        main_text = "\n".join(p.text for p in main_doc.paragraphs)
        assert "完成率实现了50%" in main_text


@pytest.mark.asyncio
async def test_api_export_returns_zip(
    db_session: AsyncSession, client, test_user: User
) -> None:
    """API 链路：路由挂载 + hr:training:export 权限 + zip 响应头 + 中文文件名编码。"""
    from app.main import app
    from app.modules.hr.deps import get_hr_scope

    await _seed_variety_department(db_session)

    async def _all() -> HrAccessContext:
        return _all_scope(test_user)

    app.dependency_overrides[get_hr_scope] = _all
    try:
        res = await client.get(
            "/api/v1/hr/training-annual-summary/export?year=2026&department=总结测试一部"
        )
        assert res.status_code == 200, res.text
        assert res.headers["content-type"].startswith("application/zip")
        assert "filename*=utf-8''" in res.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            assert "2026年度培训总结-总结测试一部·万古.docx" in archive.namelist()
    finally:
        app.dependency_overrides.clear()

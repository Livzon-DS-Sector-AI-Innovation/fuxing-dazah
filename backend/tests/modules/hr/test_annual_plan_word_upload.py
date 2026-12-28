"""年度培训计划 Word 直传 + 品种限定 — 业务规则测试。

覆盖 2026-12-25 的两条新口径：
1. Word 模板直传：部门计划（TEM.01.1101.004，部门取抬头「制定部门」）与厂级实施表
   （TEM.01.1107.003，整份归厂级、矩阵按月份摊平），.doc 经 LibreOffice 转 .docx；
2. 部门-品种限定：受限用户上传 Excel 时，授权部门带品种限定的，行里的品种必须都在
   授权品种内，越权整份 422（没写品种 /「——」算部门级内容放行）。

走 service 层（真实 DB 回滚）为主，API 全链路各一条。.doc 转换用例只在跑得起来
LibreOffice（服务器镜像 / 本地开发机）的环境里执行，其余环境跳过。
"""

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from tests.modules.hr.conftest import _rand

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "annual_plan"

# 本地开发机的定制版 LibreOffice 自建不了用户配置目录（服务器发行版 soffice 可以），
# .doc 用例要先找到现成的配置模板预置给转换进程
_PROFILE_SEED_CANDIDATES = (
    "/Applications/ZCode.app/Contents/Resources/glm/packages/documents-plugin/scripts/libreoffice-profile",
    "/Applications/ZCode.app/Contents/Resources/glm/packages/presentations-plugin/scripts/libreoffice-profile",
)


def _doc_convert_ready(monkeypatch: pytest.MonkeyPatch) -> bool:
    """环境能不能跑 .doc → .docx 转换；能就顺手把 profile 模板挂上，不能返回 False（跳过用例）。"""
    from app.modules.hr.service import annual_plan_word as apw

    if apw._find_soffice() is None:
        return False
    for seed in _PROFILE_SEED_CANDIDATES:
        if Path(seed).is_dir():
            monkeypatch.setattr(apw, "_PROFILE_SEED", Path(seed))
            return True
    return True  # 服务器发行版 soffice 不需要预置


# ── Word 文档构造 ──


def _dept_plan_docx(dept: str, year: int, rows: list[list[str]]) -> bytes:
    """构造部门计划 Word（TEM.01.1101.004 形态）：抬头两段 + 8 列明细表。"""
    from docx import Document

    doc = Document()
    doc.add_paragraph(f"{year} 年度培训计划（{year}年）")
    doc.add_paragraph(
        f"TEM.01.1101.004　制定部门：{dept}　版本号：1　制定日期：{year - 1}年12月20日"
    )
    table = doc.add_table(rows=1 + len(rows), cols=8)
    headers = [
        "培训时间",
        "培训内容",
        "授课单位/授课人",
        "培训对象",
        "课时",
        "培训方式",
        "实施日期",
        "备注/（变更情况及其他）",
    ]
    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h
    for r, values in enumerate(rows, start=1):
        for i, v in enumerate(values):
            table.rows[r].cells[i].text = v
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _factory_plan_docx(courses: list[dict[str, Any]]) -> bytes:
    """构造厂级实施表 Word（TEM.01.1107.003 形态）：类别/课程/授课/对象/情况确认 + 月份 1~12 矩阵。

    标题年度写 2027；courses 每项：{category, course, unit, audience, confirm, months: list[int]}。
    """
    from docx import Document

    doc = Document()
    doc.add_paragraph("丽珠集团福州福兴医药有限公司")
    doc.add_paragraph("2027 年厂级培训计划/实施表")
    doc.add_paragraph("TEM.01.1107.003（1/1）                版本号：")
    table = doc.add_table(rows=2 + len(courses), cols=18)
    headers = [
        "类别",
        "课程名称",
        "授课单位/培训师",
        "培训对象",
        "情况确认",
        "月 份",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "实施确认/确认人/日期",
    ]
    for i, h in enumerate(headers):
        table.rows[0].cells[i].text = h
    for m in range(1, 13):
        table.rows[1].cells[4 + m].text = str(m)
    for r, spec in enumerate(courses, start=2):
        cells = table.rows[r].cells
        cells[0].text = spec["category"]
        cells[1].text = spec["course"]
        cells[2].text = spec["unit"]
        cells[3].text = spec["audience"]
        cells[4].text = spec["confirm"]
        for m in spec.get("months", []):
            cells[4 + m].text = "√"
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _factory_courses() -> list[dict[str, Any]]:
    """标准的一对课程行 + 特殊说明行 + 表内落款行（完整模板形态）。"""
    return [
        {
            "category": "管理体系",
            "course": "",
            "unit": "",
            "audience": "",
            "confirm": "计划",
            "months": [],
        },
        {
            "category": "管理体系",
            "course": "",
            "unit": "",
            "audience": "",
            "confirm": "实施",
            "months": [],
        },
        {
            "category": "质量体系",
            "course": "基础知识",
            "unit": "",
            "audience": "",
            "confirm": "计划",
            "months": [],
        },
        {
            "category": "质量体系",
            "course": "基础知识",
            "unit": "",
            "audience": "",
            "confirm": "实施",
            "months": [],
        },
        {
            "category": "新员工培训",
            "course": "",
            "unit": "",
            "audience": "",
            "confirm": "根据新进人员入职时间统筹安排",
            "months": [],
        },
        {
            "category": "",
            "course": "",
            "unit": "",
            "audience": "",
            "confirm": "审核人/日期",
            "months": [],
        },
    ]


# ═══════════════════════════════════════════════════════════════
# 部门计划 Word：导入与字段映射
# ═══════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_word_dept_docx_imports_all_fields(db_session: Any) -> None:
    """部门计划 Word（.docx）导入：部门取抬头「制定部门」、年度取标题段，8 列字段全部落库。"""
    from sqlalchemy import select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
    from app.modules.hr.service import EmployeeService

    dept = _rand("Word部门")
    result = await EmployeeService(db_session).upload_annual_plan(
        _dept_plan_docx(
            dept,
            2027,
            [
                [
                    "3月",
                    "GMP基础知识培训",
                    "质量部/张工",
                    f"{dept}全体员工",
                    "8",
                    "面授",
                    "2027年3月15日",
                    "重点课程",
                ]
            ],
        ),
        filename="部门年度培训计划.docx",
    )
    assert result["created"] == 1, result
    plan = (
        (
            await db_session.execute(
                select(AnnualTrainingPlan).where(
                    AnnualTrainingPlan.year == 2027,
                    AnnualTrainingPlan.department == dept,
                )
            )
        )
        .scalars()
        .one()
    )
    # 明细断言直接查明细表（关系懒加载在 async 下不可用）
    items = (
        (
            await db_session.execute(
                select(AnnualTrainingPlanItem).where(
                    AnnualTrainingPlanItem.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(items) == 1
    row = items[0]
    assert row.month == "3月"
    assert row.content_and_textbook == "GMP基础知识培训"
    assert row.position_and_count == "质量部/张工"
    assert row.target_audience == f"{dept}全体员工"
    assert row.duration_hours == 8.0
    assert row.training_method == "面授"
    assert str(row.confirm_date) == "2027-03-15"
    assert row.remarks == "重点课程"


@pytest.mark.asyncio
async def test_word_dept_docx_missing_department_rejected(db_session: Any) -> None:
    """抬头没填「制定部门」的部门计划 Word：导入报错并提示去抬头填写（模板空表单的常见形态）。"""
    from docx import Document

    from app.modules.hr.service import EmployeeService

    doc = Document()
    doc.add_paragraph("2027 年度培训计划（2027年）")
    doc.add_paragraph(
        "TEM.01.1101.004               制定部门：                     版本号："
    )
    table = doc.add_table(rows=2, cols=8)
    for i, h in enumerate(
        [
            "培训时间",
            "培训内容",
            "授课单位/授课人",
            "培训对象",
            "课时",
            "培训方式",
            "实施日期",
            "备注",
        ]
    ):
        table.rows[0].cells[i].text = h
    buf = BytesIO()
    doc.save(buf)

    with pytest.raises(ValueError) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            buf.getvalue(),
            filename="空模板.docx",
        )
    assert "制定部门" in str(exc_info.value)


@pytest.mark.asyncio
async def test_word_dept_docx_scoped_imports_owned_by_uploader(
    db_session: Any, test_user: Any
) -> None:
    """受限用户传自己授权部门的 Word：照常导入，计划落上传人名下（created_by，仅自己可见口径）。"""
    from sqlalchemy import func, select

    from app.modules.hr.models import AnnualTrainingPlan
    from app.modules.hr.service import EmployeeService

    dept = _rand("Word授权部")
    result = await EmployeeService(db_session).upload_annual_plan(
        _dept_plan_docx(dept, 2027, [["3月", "GMP基础知识培训"]]),
        allowed_departments={dept},
        uploader_id=test_user.id,
        filename="部门年度培训计划.docx",
    )
    assert result["created"] == 1
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(AnnualTrainingPlan)
            .where(
                AnnualTrainingPlan.year == 2027,
                AnnualTrainingPlan.department == dept,
                AnnualTrainingPlan.created_by == test_user.id,
            )
        )
    ).scalar()
    assert count == 1


@pytest.mark.asyncio
async def test_word_dept_docx_scoped_rejects_other_department(db_session: Any) -> None:
    """受限用户传抬头部门不在授权范围的 Word：整份 422 报「制定部门」越权，任何行不落库。"""
    from fastapi import HTTPException
    from sqlalchemy import func, select

    from app.modules.hr.models import AnnualTrainingPlan
    from app.modules.hr.service import EmployeeService

    dept_own, dept_other = _rand("Word本部门"), _rand("Word他部门")
    with pytest.raises(HTTPException) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            _dept_plan_docx(dept_other, 2027, [["3月", "GMP基础知识培训"]]),
            allowed_departments={dept_own},
            filename="部门年度培训计划.docx",
        )
    assert exc_info.value.status_code == 422
    assert f"制定部门「{dept_other}」" in str(exc_info.value.detail)
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(AnnualTrainingPlan)
            .where(AnnualTrainingPlan.year == 2027),
        )
    ).scalar()
    assert count == 0


# ═══════════════════════════════════════════════════════════════
# 厂级实施表 Word：矩阵摊平与权限
# ═══════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_word_factory_docx_expands_months_and_skips_impl(db_session: Any) -> None:
    """厂级实施表 Word：整份归厂级；一门课勾了几个计划月份就摊几行，没勾出无月份行；
    「实施」行与表内落款行不导入；类别+课程名称拼成培训内容。"""
    from sqlalchemy import select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
    from app.modules.hr.service import EmployeeService

    content = _factory_plan_docx(
        [
            {
                "category": "管理体系",
                "course": "",
                "unit": "质量部",
                "audience": "全体员工",
                "confirm": "计划",
                "months": [3, 5],
            },
            {
                "category": "管理体系",
                "course": "",
                "unit": "",
                "audience": "",
                "confirm": "实施",
                "months": [4],
            },
            {
                "category": "质量体系",
                "course": "基础知识",
                "unit": "质量部",
                "audience": "全员",
                "confirm": "计划",
                "months": [],
            },
            {
                "category": "质量体系",
                "course": "基础知识",
                "unit": "",
                "audience": "",
                "confirm": "实施",
                "months": [],
            },
            {
                "category": "新员工培训",
                "course": "",
                "unit": "",
                "audience": "",
                "confirm": "根据新进人员入职时间统筹安排",
                "months": [],
            },
            {
                "category": "",
                "course": "",
                "unit": "",
                "audience": "",
                "confirm": "审核人/日期",
                "months": [],
            },
        ]
    )
    result = await EmployeeService(db_session).upload_annual_plan(
        content,
        filename="年总培训计划实施表.docx",
    )
    assert result["created"] == 4, result
    assert result["factory_level"] == 4
    plan = (
        (
            await db_session.execute(
                select(AnnualTrainingPlan).where(
                    AnnualTrainingPlan.year == 2027,
                    AnnualTrainingPlan.department == "厂级",
                )
            )
        )
        .scalars()
        .one()
    )
    items = (
        (
            await db_session.execute(
                select(AnnualTrainingPlanItem).where(
                    AnnualTrainingPlanItem.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    by_key = {(i.content_and_textbook, i.month): i for i in items}
    # 管理体系勾了 3、5 两个月份 → 两条；实施行的 4 月不导入
    assert ("管理体系", "3月") in by_key and ("管理体系", "5月") in by_key
    assert ("管理体系", "4月") not in by_key
    assert ("质量体系-基础知识", None) in by_key
    # 新员工培训：特殊说明行，说明文字进备注
    newcomer = by_key[("新员工培训", None)]
    assert newcomer.remarks == "根据新进人员入职时间统筹安排"
    # 授课单位 / 培训对象照常落库
    assert by_key[("管理体系", "3月")].position_and_count == "质量部"
    assert by_key[("质量体系-基础知识", None)].target_audience == "全员"


@pytest.mark.asyncio
async def test_word_factory_docx_scoped_user_rejected(db_session: Any) -> None:
    """受限用户传厂级实施表 Word：整份 422——厂级计划仅可由全量范围管理员上传。"""
    from fastapi import HTTPException

    from app.modules.hr.service import EmployeeService

    dept = _rand("厂级受限部")
    with pytest.raises(HTTPException) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            _factory_plan_docx(_factory_courses()),
            allowed_departments={dept},
            filename="年总培训计划实施表.docx",
        )
    assert exc_info.value.status_code == 422
    assert "厂级" in str(exc_info.value.detail)


# ═══════════════════════════════════════════════════════════════
# 真实 .doc 模板（LibreOffice 转换链路，环境不齐则跳过）
# ═══════════════════════════════════════════════════════════════


@pytest.mark.skipif(
    not (FIXTURE_DIR / "TEM.01.1107.003 年总培训计划实施表---2026.12.31.doc").is_file(),
    reason="真实 .doc 模板 fixture 缺失",
)
@pytest.mark.asyncio
async def test_word_factory_doc_real_template_imports(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实厂级实施表 .doc 模板经 LibreOffice 转换导入：整份归厂级、年度按文件名兜底解析，
    四类课程（管理体系 / 质量体系-基础知识 / EHS体系 / 新员工培训）齐全，成对空模板行去重后不翻倍。

    年度用远期年份的文件名兜底（2097，同 _FACTORY_TEST_YEAR 的隔离口径）：厂级计划在库里
    是全厂唯一一份，不复用 2026 的话会撞上开发库的既有数据。
    """
    if not _doc_convert_ready(monkeypatch):
        pytest.skip("环境没有 LibreOffice，.doc 转换用例跳过")

    from sqlalchemy import select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
    from app.modules.hr.service import EmployeeService

    content = (
        FIXTURE_DIR / "TEM.01.1107.003 年总培训计划实施表---2026.12.31.doc"
    ).read_bytes()
    result = await EmployeeService(db_session).upload_annual_plan(
        content,
        filename="TEM.01.1107.003 年总培训计划实施表---2097.12.31.doc",
    )
    assert result["created"] == 4, result
    plan = (
        (
            await db_session.execute(
                select(AnnualTrainingPlan).where(
                    AnnualTrainingPlan.year == 2097,
                    AnnualTrainingPlan.department == "厂级",
                )
            )
        )
        .scalars()
        .one()
    )
    contents = {
        i.content_and_textbook
        for i in (
            await db_session.execute(
                select(AnnualTrainingPlanItem).where(
                    AnnualTrainingPlanItem.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    }
    assert contents == {"管理体系", "质量体系-基础知识", "EHS体系", "新员工培训"}


@pytest.mark.skipif(
    not (FIXTURE_DIR / "TEM.01.1101.004 员工年度培训计划（年）.doc").is_file(),
    reason="真实 .doc 模板 fixture 缺失",
)
@pytest.mark.asyncio
async def test_word_dept_doc_real_template_requires_department(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实部门计划 .doc 空模板（抬头没填制定部门）：报错提示去抬头填写，不能把「版本号」误当部门。"""
    if not _doc_convert_ready(monkeypatch):
        pytest.skip("环境没有 LibreOffice，.doc 转换用例跳过")

    from app.modules.hr.service import EmployeeService

    content = (FIXTURE_DIR / "TEM.01.1101.004 员工年度培训计划（年）.doc").read_bytes()
    with pytest.raises(ValueError) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            content,
            filename="TEM.01.1101.004 员工年度培训计划（年）.doc",
        )
    assert "制定部门" in str(exc_info.value)


# ═══════════════════════════════════════════════════════════════
# 部门-品种限定（Excel 上传）
# ═══════════════════════════════════════════════════════════════


def _plan_xlsx_with_variety(rows: list[tuple[str, str, str, str]]) -> bytes:
    """构造带「品种」列的年度计划 Excel：表头（年度/部门/品种/培训内容）+ 数据行。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["年度", "部门", "品种", "培训内容及使用教材"])
    for row in rows:
        ws.append(list(row))
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_upload_rejects_variety_outside_grant(db_session: Any) -> None:
    """受限用户上传：授权部门带品种限定（甲、乙）时，行品种「丙」越权——整份 422 报行号与品种，任何行不落库。"""
    from fastapi import HTTPException
    from sqlalchemy import func, select

    from app.modules.hr.models import AnnualTrainingPlan
    from app.modules.hr.service import EmployeeService

    dept = _rand("品种部")
    with pytest.raises(HTTPException) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            _plan_xlsx_with_variety(
                [
                    ("2026", dept, "甲", "授权品种的培训"),
                    ("2026", dept, "丙", "越权品种的培训"),
                ]
            ),
            allowed_departments={dept},
            scoped_varieties={dept: frozenset({"甲", "乙"})},
        )
    assert exc_info.value.status_code == 422
    detail = str(exc_info.value.detail)
    assert "第3行" in detail and "丙" in detail and "品种" in detail
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(AnnualTrainingPlan)
            .where(AnnualTrainingPlan.department == dept),
        )
    ).scalar()
    assert count == 0


@pytest.mark.asyncio
async def test_upload_variety_blank_or_dash_passes(db_session: Any) -> None:
    """品种列没写、写「——」（没填品种的标记）：算部门级内容放行——品种限定只收窄具体对象，不拦整份部门计划。"""
    from app.modules.hr.service import EmployeeService

    dept = _rand("品种放行部")
    result = await EmployeeService(db_session).upload_annual_plan(
        _plan_xlsx_with_variety(
            [
                ("2026", dept, "甲", "授权品种的培训"),
                ("2026", dept, "", "没写品种的培训"),
                ("2026", dept, "——", "没填品种标记的培训"),
            ]
        ),
        allowed_departments={dept},
        scoped_varieties={dept: frozenset({"甲", "乙"})},
    )
    assert result["created"] == 3, result


@pytest.mark.asyncio
async def test_upload_variety_not_limited_without_grant(db_session: Any) -> None:
    """授权部门没带品种限定（整部门授权）：行里的任何品种都放行——「部门-品种（若有）」只在授权带了品种时收窄。"""
    from app.modules.hr.service import EmployeeService

    dept = _rand("整部门授权")
    result = await EmployeeService(db_session).upload_annual_plan(
        _plan_xlsx_with_variety(
            [
                ("2026", dept, "丙", "任意品种的培训"),
            ]
        ),
        allowed_departments={dept},
        scoped_varieties={},
    )
    assert result["created"] == 1, result


@pytest.mark.asyncio
async def test_upload_variety_multi_value_row_rejected(db_session: Any) -> None:
    """品种列写多个（顿号分隔）：其中任一品种越权即整份 422——按人取数时这一行会带出越权品种的人。"""
    from fastapi import HTTPException

    from app.modules.hr.service import EmployeeService

    dept = _rand("多品种部")
    with pytest.raises(HTTPException) as exc_info:
        await EmployeeService(db_session).upload_annual_plan(
            _plan_xlsx_with_variety(
                [
                    ("2026", dept, "甲、丙", "跨品种的培训"),
                ]
            ),
            allowed_departments={dept},
            scoped_varieties={dept: frozenset({"甲"})},
        )
    assert exc_info.value.status_code == 422
    assert "丙" in str(exc_info.value.detail)


# ═══════════════════════════════════════════════════════════════
# API 全链路
# ═══════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_api_upload_word_docx_scoped_full_cycle(
    client: Any,
    test_user: Any,
) -> None:
    """API 全链路（受限范围覆写）：.docx 部门计划上传 200 落库；.xls 仍是 400 提示另存。"""
    from app.main import app as fastapi_app
    from tests.modules.hr.support import use_scope

    dept = _rand("API Word部")
    use_scope(fastapi_app, test_user, frozenset({dept}))

    resp = await client.post(
        "/api/v1/hr/annual-training-plans/upload",
        files={
            "file": (
                "部门年度培训计划.docx",
                _dept_plan_docx(
                    dept,
                    2027,
                    [
                        ["3月", "GMP基础知识培训"],
                    ],
                ),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["created"] == 1

    resp_xls = await client.post(
        "/api/v1/hr/annual-training-plans/upload",
        files={"file": ("计划.xls", b"\xd0\xcf\x11\xe0", "application/vnd.ms-excel")},
    )
    assert resp_xls.status_code == 400
    assert ".xls" in resp_xls.json()["message"]

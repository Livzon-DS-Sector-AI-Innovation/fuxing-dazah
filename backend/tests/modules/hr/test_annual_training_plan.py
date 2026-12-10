"""年度培训计划 — 业务规则测试。

覆盖年度培训计划的 CRUD、年份+部门唯一性等核心规则。
走 service 层（真实 DB 回滚）。
"""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateException, NotFoundException
from app.modules.hr.models import AnnualTrainingPlan
from app.modules.hr.schemas import AnnualTrainingPlanCreate, AnnualTrainingPlanUpdate
from app.modules.hr.service import AnnualTrainingPlanService
from tests.modules.hr.conftest import _rand

# ── 辅助函数 ──

async def _make_plan(
    db: AsyncSession,
    *,
    year: int = 2025,
    department: str | None = None,
) -> AnnualTrainingPlan:
    """经 service 创建一个年度培训计划并返回。"""
    svc = AnnualTrainingPlanService(db)
    data = AnnualTrainingPlanCreate(
        year=year,
        department=department or _rand("PLAN"),
    )
    return await svc.create_plan(data)


# ═══════════════════════════════════════════════════════════════
# 创建
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_create_annual_training_plan(db_session: AsyncSession) -> None:
    """正常创建年度培训计划，默认状态为草稿。"""
    plan = await _make_plan(db_session, year=2025, department="生产部")
    assert plan.id is not None
    assert plan.year == 2025
    assert plan.department == "生产部"
    assert plan.status == "草稿"


@pytest.mark.asyncio
async def test_create_plan_duplicate_year_department_raises(db_session: AsyncSession) -> None:
    """同年+同部门重复创建应抛 DuplicateException。"""
    dept = _rand("DEPT")
    await _make_plan(db_session, year=2025, department=dept)
    with pytest.raises(DuplicateException):
        await _make_plan(db_session, year=2025, department=dept)


# ═══════════════════════════════════════════════════════════════
# 查询
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_annual_training_plan(db_session: AsyncSession) -> None:
    """按 ID 查询年度培训计划。"""
    plan = await _make_plan(db_session, year=2024, department="质量部")
    svc = AnnualTrainingPlanService(db_session)
    found = await svc.get_plan(plan.id)
    assert found.id == plan.id
    assert found.department == "质量部"


@pytest.mark.asyncio
async def test_get_plan_not_found_raises(db_session: AsyncSession) -> None:
    """查询不存在的年度培训计划应抛 NotFoundException。"""
    svc = AnnualTrainingPlanService(db_session)
    with pytest.raises(NotFoundException):
        await svc.get_plan(uuid.uuid4())


@pytest.mark.asyncio
async def test_list_plans_by_year(db_session: AsyncSession) -> None:
    """按年份过滤年度培训计划。"""
    svc = AnnualTrainingPlanService(db_session)
    plan = await _make_plan(db_session, year=2026, department=_rand("YEAR"))

    plans, total = await svc.list_plans(year=2026)
    assert total >= 1
    ids = [p.id for p in plans]
    assert plan.id in ids


@pytest.mark.asyncio
async def test_list_plans_by_department(db_session: AsyncSession) -> None:
    """按部门过滤年度培训计划。"""
    dept = _rand("DEPT")
    svc = AnnualTrainingPlanService(db_session)
    plan = await _make_plan(db_session, year=2026, department=dept)

    plans, total = await svc.list_plans(department=dept)
    assert total >= 1
    ids = [p.id for p in plans]
    assert plan.id in ids


# ═══════════════════════════════════════════════════════════════
# 更新
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_update_annual_training_plan(db_session: AsyncSession) -> None:
    """正常更新年度培训计划状态。"""
    plan = await _make_plan(db_session, year=2025, department="设备部")
    svc = AnnualTrainingPlanService(db_session)
    data = AnnualTrainingPlanUpdate(status="已发布")
    updated = await svc.update_plan(plan.id, data)
    assert updated.status == "已发布"


@pytest.mark.asyncio
async def test_update_nonexistent_plan_raises(db_session: AsyncSession) -> None:
    """更新不存在的年度培训计划应抛 NotFoundException。"""
    svc = AnnualTrainingPlanService(db_session)
    with pytest.raises(NotFoundException):
        await svc.update_plan(uuid.uuid4(), AnnualTrainingPlanUpdate(status="不存在"))


# ═══════════════════════════════════════════════════════════════
# 删除
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_delete_annual_training_plan(db_session: AsyncSession) -> None:
    """删除后查询应抛 NotFoundException。"""
    plan = await _make_plan(db_session, year=2025, department=_rand("DEL"))
    svc = AnnualTrainingPlanService(db_session)
    await svc.delete_plan(plan.id)
    with pytest.raises(NotFoundException):
        await svc.get_plan(plan.id)


# ═══════════════════════════════════════════════════════════════
# API 层
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_api_get_annual_training_plans(client: AsyncClient) -> None:
    """GET /api/v1/hr/annual-training-plans 返回 200。"""
    resp = await client.get("/api/v1/hr/annual-training-plans")
    assert resp.status_code == 200
    body = resp.json()
    assert "data" in body


@pytest.mark.asyncio
async def test_api_create_and_get_annual_training_plan(client: AsyncClient) -> None:
    """POST 创建年度培训计划→GET 详情验证。"""
    dept = _rand("APIPLAN")
    resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025,
        "department": dept,
    })
    assert resp.status_code == 201
    plan_id = resp.json()["data"]["id"]

    resp2 = await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}")
    assert resp2.status_code == 200
    assert resp2.json()["data"]["department"] == dept


@pytest.mark.asyncio
async def test_api_delete_annual_training_plan(client: AsyncClient) -> None:
    """DELETE 年度培训计划后 GET 返回 404。"""
    dept = _rand("DELPLAN")
    resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025,
        "department": dept,
    })
    plan_id = resp.json()["data"]["id"]

    await client.delete(f"/api/v1/hr/annual-training-plans/{plan_id}")
    resp2 = await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}")
    assert resp2.status_code == 404

# ═══════════════════════════════════════════════════════════════
# Excel 上传：行级数据范围过滤
# ═══════════════════════════════════════════════════════════════


def _plan_xlsx(rows: list[tuple[str, str, str]]) -> bytes:
    """构造上传用年度计划 Excel：表头（年度/部门/培训内容及使用教材）+ 数据行。"""
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["年度", "部门", "培训内容及使用教材"])
    for row in rows:
        ws.append(list(row))
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_upload_annual_plan_imports_all_when_unrestricted(db_session: AsyncSession) -> None:
    """不受限（allowed_departments=None）导入全部部门行。"""
    from sqlalchemy import func, select

    from app.modules.hr.models import AnnualTrainingPlan
    from app.modules.hr.service import EmployeeService

    dept_a, dept_b = _rand("计划甲"), _rand("计划乙")
    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx([
        ("2026", dept_a, "GMP基础培训"),
        ("2026", dept_b, "安全培训"),
    ]))
    assert result["created"] == 2
    assert result["errors"] == []
    count = (await db_session.execute(
        select(func.count()).select_from(AnnualTrainingPlan).where(
            AnnualTrainingPlan.department.in_([dept_a, dept_b]),
        )
    )).scalar()
    assert count == 2


@pytest.mark.asyncio
async def test_upload_annual_plan_filters_unauthorized_departments(db_session: AsyncSession) -> None:
    """受限用户：授权部门 + 厂级行导入，越权部门行计入 errors 跳过。"""
    from sqlalchemy import func, select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
    from app.modules.hr.service import EmployeeService

    dept_ok, dept_bad = _rand("授权部"), _rand("越权部")
    result = await EmployeeService(db_session).upload_annual_plan(
        _plan_xlsx([
            ("2026", dept_ok, "GMP基础培训"),
            ("2026", dept_bad, "安全培训"),
            ("2026", "厂级", "全员安全月"),
        ]),
        allowed_departments={dept_ok},
    )
    assert result["created"] == 2  # 授权部门 + 厂级
    assert len(result["errors"]) == 1
    assert dept_bad in result["errors"][0]
    # 越权部门的计划与明细确实未落库
    bad_plan_ids = (await db_session.execute(
        select(AnnualTrainingPlan.id).where(AnnualTrainingPlan.department == dept_bad)
    )).scalars().all()
    assert bad_plan_ids == []
    bad_items = (await db_session.execute(
        select(func.count()).select_from(AnnualTrainingPlanItem).where(
            AnnualTrainingPlanItem.content_and_textbook == "安全培训",
        )
    )).scalar()
    assert bad_items == 0


# ═══════════════════════════════════════════════════════════════
# Excel 上传：厂级行归类
# ═══════════════════════════════════════════════════════════════

# 「厂级」是固定的部门名，用远离真实数据的年度隔离，免得撞上库里已有的厂级计划
_FACTORY_TEST_YEAR = 2097


def _plan_xlsx_hr_format(rows: list[tuple[Any, ...]]) -> bytes:
    """按人事年度计划总表的列式构造 Excel：年度 / 体现部门 / 部门（主办）/ 培训内容 / 培训对象 / 培训时间。"""
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["年度", "体现部门", "部门", "培训内容", "培训对象", "培训时间"])
    for row in rows:
        ws.append(list(row))
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _plan_items(db: AsyncSession, year: int, department: str) -> list[Any]:
    """某年度某部门计划下的全部明细（计划不存在时为空）。"""
    from sqlalchemy import select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem

    rows = (await db.execute(
        select(AnnualTrainingPlanItem)
        .join(AnnualTrainingPlan, AnnualTrainingPlanItem.plan_id == AnnualTrainingPlan.id)
        .where(
            AnnualTrainingPlan.year == year,
            AnnualTrainingPlan.department == department,
            AnnualTrainingPlan.is_deleted.is_(False),
            AnnualTrainingPlanItem.is_deleted.is_(False),
        )
    )).scalars().all()
    return list(rows)


@pytest.mark.parametrize(
    ("departments", "audience", "expected"),
    [
        (["厂级", "人力资源部"], "新入职新员工", True),  # 体现部门写了厂级：主办部门不决定归属
        (["人力资源部"], "公司全体员工", True),
        (["财务部"], "公司全员", True),
        (["人力资源部"], "公司全员+外包+重要供应商", True),
        (["人力资源部"], "公司员工", True),
        (["环保工程中心"], "全体员工", True),
        (["某部门"], "全厂员工", True),
        (["某部门"], "\u3000全员（含外包）", True),  # 开头的全角空格不影响判断
        (["仓储部"], "仓储部全员", False),
        (["仓储部"], "部门全体员工", False),
        (["提炼工程二部"], "提炼工程二部全体员工", False),
        (["人力资源部"], "管理人员", False),
        (["人力资源部"], "", False),
        (["人力资源部"], None, False),
    ],
)
def test_is_factory_level_row(departments: list[str], audience: str | None, expected: bool) -> None:
    """厂级判定口径：部门列含「厂级」，或培训对象以 公司/全公司/全厂/全体/全员 开头；带部门名的「XX部全员」不算。"""
    from app.modules.hr.service import EmployeeService

    assert EmployeeService._is_factory_level_row(departments, audience) is expected


@pytest.mark.asyncio
async def test_upload_files_factory_rows_into_factory_plan(db_session: AsyncSession) -> None:
    """人事总表里的厂级行（体现部门写厂级、部门写主办部门）归入「厂级」计划，主办部门名下不留。"""
    from app.modules.hr.service import EmployeeService

    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx_hr_format([
        (_FACTORY_TEST_YEAR, "厂级", "人力资源部", "管理培训——新员工拓展培训", "新入职新员工", "7月"),
        (_FACTORY_TEST_YEAR, "厂级", "质量保证部", "洁净厂房微生物防控基础知识", "质量保证部员工", "3月"),
        (_FACTORY_TEST_YEAR, "人力资源部", "人力资源部", "部门岗位职责", "部门员工", "4月"),
    ]))

    assert result["errors"] == []
    assert (result["created"], result["factory_level"]) == (3, 2)
    factory_contents = sorted(i.content_and_textbook for i in await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级"))
    assert factory_contents == ["洁净厂房微生物防控基础知识", "管理培训——新员工拓展培训"]
    assert [i.content_and_textbook for i in await _plan_items(db_session, _FACTORY_TEST_YEAR, "人力资源部")] == ["部门岗位职责"]
    assert await _plan_items(db_session, _FACTORY_TEST_YEAR, "质量保证部") == []


@pytest.mark.asyncio
async def test_upload_files_company_wide_audience_into_factory_plan(db_session: AsyncSession) -> None:
    """培训对象是公司全员类写法的行，体现部门写的是某个部门，也归入厂级计划。"""
    from app.modules.hr.service import EmployeeService

    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx_hr_format([
        (_FACTORY_TEST_YEAR, "财务部", "财务部", "数据安全与隐私保护", "公司全员", "4月"),
        (_FACTORY_TEST_YEAR, "环保工程中心", "环保工程中心", "EHS体系—环境管理培训", "全体员工", "10月"),
    ]))

    assert result["errors"] == []
    assert result["factory_level"] == 2
    assert len(await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级")) == 2
    assert await _plan_items(db_session, _FACTORY_TEST_YEAR, "财务部") == []


@pytest.mark.parametrize("audience", ["部门全体员工", "仓储部全员", "提炼工程二部全体员工", "发酵工程一部全员", "部门员工"])
@pytest.mark.asyncio
async def test_upload_keeps_department_wide_rows_in_department_plan(db_session: AsyncSession, audience: str) -> None:
    """带部门名的「XX部全员 / 部门全体员工」是部门级培训，不能因为带「全员」「全体」被误归厂级。"""
    from app.modules.hr.service import EmployeeService

    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx_hr_format([
        (_FACTORY_TEST_YEAR, "仓储部", "仓储部", "质量保证程序（文件管理）", audience, "2月"),
    ]))

    assert result["errors"] == []
    assert result["factory_level"] == 0
    assert len(await _plan_items(db_session, _FACTORY_TEST_YEAR, "仓储部")) == 1
    assert await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级") == []


@pytest.mark.asyncio
async def test_upload_reupload_moves_row_misfiled_under_organizer(db_session: AsyncSession) -> None:
    """归类规则上线前按主办部门归错过的厂级行，重传时那一条挪进厂级计划——还是同一条明细，不另起新行。"""
    from app.modules.hr.models import AnnualTrainingPlanItem
    from app.modules.hr.service import AnnualTrainingPlanService, EmployeeService

    legacy_plan = await AnnualTrainingPlanService(db_session).create_plan(
        AnnualTrainingPlanCreate(year=_FACTORY_TEST_YEAR, department="人力资源部")
    )
    legacy = AnnualTrainingPlanItem(
        plan_id=legacy_plan.id,
        content_and_textbook="管理培训——新员工拓展培训",
        target_audience="新入职新员工",
        month="7月",
    )
    db_session.add(legacy)
    await db_session.flush()
    legacy_id = legacy.id

    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx_hr_format([
        (_FACTORY_TEST_YEAR, "厂级", "人力资源部", "管理培训——新员工拓展培训", "新入职新员工", "7月"),
    ]))

    assert result["errors"] == []
    assert (result["created"], result["moved_to_factory"]) == (0, 1)
    assert await _plan_items(db_session, _FACTORY_TEST_YEAR, "人力资源部") == []
    factory_items = await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级")
    assert [i.id for i in factory_items] == [legacy_id]


@pytest.mark.asyncio
async def test_upload_reupload_leaves_lookalike_row_in_organizer_plan(db_session: AsyncSession) -> None:
    """主办部门计划下只是内容、月份相同而培训对象不同的明细，不是那条归错的厂级行——留在原处，厂级另起新行。"""
    from app.modules.hr.models import AnnualTrainingPlanItem
    from app.modules.hr.service import AnnualTrainingPlanService, EmployeeService

    legacy_plan = await AnnualTrainingPlanService(db_session).create_plan(
        AnnualTrainingPlanCreate(year=_FACTORY_TEST_YEAR, department="人力资源部")
    )
    db_session.add(AnnualTrainingPlanItem(
        plan_id=legacy_plan.id,
        content_and_textbook="管理培训——新员工拓展培训",
        target_audience="人力资源部新员工",
        month="7月",
    ))
    await db_session.flush()

    result = await EmployeeService(db_session).upload_annual_plan(_plan_xlsx_hr_format([
        (_FACTORY_TEST_YEAR, "厂级", "人力资源部", "管理培训——新员工拓展培训", "新入职新员工", "7月"),
    ]))

    assert result["errors"] == []
    assert (result["created"], result["moved_to_factory"]) == (1, 0)
    organizer_items = await _plan_items(db_session, _FACTORY_TEST_YEAR, "人力资源部")
    assert [i.target_audience for i in organizer_items] == ["人力资源部新员工"]
    assert len(await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级")) == 1


@pytest.mark.asyncio
async def test_upload_factory_row_scope_follows_organizer_department(db_session: AsyncSession) -> None:
    """受限用户传厂级行仍按「部门」列（主办部门）判数据范围：本部门主办的进厂级，别的部门主办的跳过。"""
    from app.modules.hr.service import EmployeeService

    result = await EmployeeService(db_session).upload_annual_plan(
        _plan_xlsx_hr_format([
            (_FACTORY_TEST_YEAR, "厂级", "人力资源部", "管理培训——管理能力提升", "管理人员", "9月"),
            (_FACTORY_TEST_YEAR, "厂级", "安全工程中心", "安全生产知识培训", "公司全员", "11月"),
        ]),
        allowed_departments={"人力资源部"},
    )

    assert (result["created"], result["factory_level"]) == (1, 1)
    assert len(result["errors"]) == 1
    assert "安全工程中心" in result["errors"][0]
    assert len(await _plan_items(db_session, _FACTORY_TEST_YEAR, "厂级")) == 1


@pytest.mark.asyncio
async def test_api_upload_message_reports_factory_rows(client: AsyncClient) -> None:
    """上传结果提示里写明归入厂级的条数，上传的人不用进厂级计划核对也知道厂级行被识别了。"""
    resp = await client.post(
        "/api/v1/hr/annual-training-plans/upload",
        files={"file": (
            "计划.xlsx",
            _plan_xlsx_hr_format([
                (_FACTORY_TEST_YEAR, "厂级", "人力资源部", "管理培训——管理能力提升", "管理人员", "9月"),
                (_FACTORY_TEST_YEAR, "财务部", "财务部", "数据安全与隐私保护", "公司全员", "4月"),
                (_FACTORY_TEST_YEAR, "仓储部", "仓储部", "仓库清洁卫生", "仓储部全员", "3月"),
            ]),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["message"] == "新增 3 条，更新 0 条，其中 2 条归入厂级"
    assert body["data"]["moved_to_factory"] == 0

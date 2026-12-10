"""入职记录 — 业务规则测试。

覆盖入职台账列表视图（数据源=员工档案，按入职年份自动归类）、
年份聚合、台账记录删除等核心规则。
员工由创建/飞书同步进入员工档案后自动出现在台账视图，无需手动登记。
走 service 层（真实 DB 回滚）。
"""

import uuid
from datetime import UTC, date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.modules.hr.service import OnboardingRecordService
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import make_employee as _make_employee

# ═══════════════════════════════════════════════════════════════
# 台账列表视图（数据源=员工档案）
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_list_onboarding_records(db_session: AsyncSession) -> None:
    """员工档案里的员工自动出现在台账视图，往年入职也在全量列表。"""
    await _make_employee(db_session, name="入职测试员", hire_date=date.today().replace(year=date.today().year - 1))
    svc = OnboardingRecordService(db_session)
    records, total = await svc.list_records(keyword="入职测试员")
    assert total >= 1
    names = [r.name for r in records]
    assert "入职测试员" in names


@pytest.mark.asyncio
async def test_list_onboarding_records_by_department(db_session: AsyncSession) -> None:
    """按部门过滤台账视图。"""
    dept_name = _rand("DEPART")
    await _make_employee(db_session, name="部门员工", department=dept_name)
    svc = OnboardingRecordService(db_session)
    records, total = await svc.list_records(department=dept_name)
    assert total >= 1
    for r in records:
        assert r.department == dept_name


@pytest.mark.asyncio
async def test_list_onboarding_records_by_year(db_session: AsyncSession) -> None:
    """按入职年份归类：年份过滤命中当年入职、排除往年入职。"""
    this_year = date.today().year
    await _make_employee(db_session, name="当年入职员", hire_date=date(this_year, 3, 1))
    await _make_employee(db_session, name="往年入职员", hire_date=date(this_year - 1, 3, 1))
    svc = OnboardingRecordService(db_session)

    records, total = await svc.list_records(year=this_year, keyword="入职员")
    assert total == 1
    assert records[0].name == "当年入职员"

    records_prev, total_prev = await svc.list_records(year=this_year - 1, keyword="入职员")
    assert total_prev == 1
    assert records_prev[0].name == "往年入职员"


@pytest.mark.asyncio
async def test_list_onboarding_records_by_employment(db_session: AsyncSession) -> None:
    """是否在职筛选按员工 status 派生：非「离职」即在职。"""
    await _make_employee(db_session, name="在职台账员")
    svc = OnboardingRecordService(db_session)
    records, total = await svc.list_records(is_employed="是", keyword="在职台账员")
    assert total == 1  # 新建员工 status 默认「待审批」，派生为在职


@pytest.mark.asyncio
async def test_list_onboarding_hire_years(db_session: AsyncSession) -> None:
    """年份选项聚合：员工档案入职日期的 distinct 年份降序返回。"""
    this_year = date.today().year
    await _make_employee(db_session, name="年份甲", hire_date=date(this_year, 1, 15))
    await _make_employee(db_session, name="年份乙", hire_date=date(this_year - 2, 6, 1))
    svc = OnboardingRecordService(db_session)
    years = await svc.list_hire_years()
    assert this_year in years
    assert this_year - 2 in years
    assert years == sorted(years, reverse=True)


@pytest.mark.asyncio
async def test_ledger_sources_empty_without_records(db_session: AsyncSession) -> None:
    """无系统内入职流程记录的员工，来源映射为空（前端显示「员工档案」）。"""
    svc = OnboardingRecordService(db_session)
    assert await svc.ledger_sources([]) == {}
    sources = await svc.ledger_sources([_rand("NOEXIST")])
    assert sources == {}


@pytest.mark.asyncio
async def test_ledger_sources_maps_latest_record_source(db_session: AsyncSession) -> None:
    """台账表里有系统内入职流程记录的员工，按工号映射出 created_at 最新一条记录的来源；
    source 为空的记录不参与映射（前端按「员工档案」口径显示）。"""
    from datetime import datetime, timedelta

    from app.modules.hr.models import Employee, OnboardingRecord

    now = datetime.now(UTC)
    number = _rand("SRC")
    db_session.add(Employee(
        employee_number=number, name="来源映射员工", department="来源部",
        position="操作工", status="在职", hire_date=date.today(),
    ))
    db_session.add_all([
        # 早的记录：招聘入职 → 较新的记录：飞书同步，映射应取后者
        OnboardingRecord(
            employee_number=number, name="来源映射员工", department="来源部",
            position="操作工", hire_date=date.today(),
            source="招聘入职", created_at=now - timedelta(days=2),
        ),
        OnboardingRecord(
            employee_number=number, name="来源映射员工", department="来源部",
            position="操作工", hire_date=date.today(),
            source="飞书同步", created_at=now - timedelta(days=1),
        ),
    ])
    await db_session.flush()

    svc = OnboardingRecordService(db_session)
    sources = await svc.ledger_sources([number])
    assert sources == {number: "飞书同步"}

    # 台账里只有无来源记录的工号不出现在映射里
    empty_no = _rand("NOSRC")
    db_session.add(OnboardingRecord(
        employee_number=empty_no, name="无来源员工", department="来源部",
        position="操作工", hire_date=date.today(),
    ))
    await db_session.flush()
    assert await svc.ledger_sources([empty_no]) == {}


@pytest.mark.asyncio
async def test_get_onboarding_record_not_found_raises(db_session: AsyncSession) -> None:
    """查询不存在的入职记录应抛 NotFoundException。"""
    svc = OnboardingRecordService(db_session)
    with pytest.raises(NotFoundException):
        await svc.get_record(uuid.uuid4())


# ═══════════════════════════════════════════════════════════════
# 台账记录删除（保留的系统内记录清理）
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_delete_onboarding_record(db_session: AsyncSession) -> None:
    """删除入职记录后查询应抛 NotFoundException。"""
    await _make_employee(db_session, name="待删入职员工")
    svc = OnboardingRecordService(db_session)
    records, _ = await svc.list_records(keyword="待删入职员工")
    assert len(records) >= 1

    # 创建员工自动生成的台账记录（员工视图返回 Employee，需经台账表定位记录）
    from sqlalchemy import select

    from app.modules.hr.models import OnboardingRecord
    rec = (await db_session.execute(
        select(OnboardingRecord).where(OnboardingRecord.name == "待删入职员工")
    )).scalars().first()
    assert rec is not None

    await svc.delete_record(rec.id)
    with pytest.raises(NotFoundException):
        await svc.get_record(rec.id)


# ═══════════════════════════════════════════════════════════════
# API 层
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_api_get_onboarding_records(db_session: AsyncSession, client: AsyncClient) -> None:
    """GET /api/v1/hr/onboarding-records 返回 200：按唯一关键字过滤能命中刚创建员工
    的台账视图行，行内字段与员工档案一致。"""
    dept = _rand("ONBAPI")
    emp = await _make_employee(db_session, name="入职API测试员", department=dept)

    resp = await client.get(
        "/api/v1/hr/onboarding-records", params={"keyword": emp.employee_number},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["total"] == 1
    assert len(body["data"]) == 1
    row = body["data"][0]
    assert row["employee_number"] == emp.employee_number
    assert row["name"] == "入职API测试员"
    assert row["department"] == dept


@pytest.mark.asyncio
async def test_api_get_onboarding_records_by_year(client: AsyncClient) -> None:
    """GET /api/v1/hr/onboarding-records?year= 支持按入职年份归类。"""
    resp = await client.get(f"/api/v1/hr/onboarding-records?year={date.today().year}")
    assert resp.status_code == 200
    body = resp.json()
    assert "data" in body
    for item in body["data"]:
        assert (item.get("hire_date") or "")[:4] == str(date.today().year)


@pytest.mark.asyncio
async def test_api_get_onboarding_records_employed_derived(db_session: AsyncSession, client: AsyncClient) -> None:
    """API 返回的 is_employed 由员工 status 派生：离职员工标「否」，其余标「是」；
    路由默认 is_employed=「是」，只看在职口径时离职员工不出现。"""
    from datetime import date as _date

    from app.modules.hr.models import Employee

    tag = _rand("DERIVED")
    active_no, left_no = _rand("ACT"), _rand("LEFT")
    db_session.add_all([
        Employee(employee_number=active_no, name=f"在职口径{tag}", department="口径部",
                 position="操作工", status="在职", hire_date=_date.today()),
        Employee(employee_number=left_no, name=f"离职口径{tag}", department="口径部",
                 position="操作工", status="离职", hire_date=_date.today()),
    ])
    await db_session.flush()

    # 默认（路由默认 is_employed="是"）：只见在职员工
    default_resp = await client.get(
        "/api/v1/hr/onboarding-records", params={"keyword": tag},
    )
    assert default_resp.status_code == 200, default_resp.text
    default_numbers = {r["employee_number"] for r in default_resp.json()["data"]}
    assert default_numbers == {active_no}

    # is_employed="是"：在职员工映射为「是」
    employed = await client.get(
        "/api/v1/hr/onboarding-records",
        params={"keyword": tag, "is_employed": "是"},
    )
    rows = {r["employee_number"]: r for r in employed.json()["data"]}
    assert rows[active_no]["is_employed"] == "是"

    # is_employed="否"：只有离职员工，映射为「否」
    departed = await client.get(
        "/api/v1/hr/onboarding-records",
        params={"keyword": tag, "is_employed": "否"},
    )
    assert departed.status_code == 200, departed.text
    departed_rows = {r["employee_number"]: r for r in departed.json()["data"]}
    assert set(departed_rows) == {left_no}
    assert departed_rows[left_no]["is_employed"] == "否"


@pytest.mark.asyncio
async def test_api_get_onboarding_filter_options(client: AsyncClient) -> None:
    """GET /api/v1/hr/onboarding-records/filter-options 返回年份聚合。"""
    resp = await client.get("/api/v1/hr/onboarding-records/filter-options")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "years" in data
    assert isinstance(data["years"], list)

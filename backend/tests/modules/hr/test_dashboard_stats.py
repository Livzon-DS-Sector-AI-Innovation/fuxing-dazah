"""人事仪表盘统计（GET /dashboard/stats）：KPI 口径 + 数据范围过滤。

部门名用随机后缀隔离共享库数据；受限范围断言用精确值，
不限权范围只断言结构（共享库已有数据无法穷举）。
"""

from collections.abc import Awaitable, Callable
from datetime import date, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import DepartureRecord, Employee
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand


def _mk_employee(
    *, department: str, education: str | None = "本科", status: str = "在职",
    hire_date: date | None = None, departure_date: date | None = None,
    is_deleted: bool = False, birth_year: int | None = None,
    status_category: str | None = None, gender: str | None = None,
    contract_end_date: date | None = None,
) -> Employee:
    return Employee(
        employee_number=_rand("DASH"),
        name="仪表盘员工",
        department=department,
        position="操作工",
        hire_date=hire_date or date(2020, 1, 1),
        education=education,
        status=status,
        departure_date=departure_date,
        is_deleted=is_deleted,
        birth_year=birth_year,
        status_category=status_category,
        gender=gender,
        contract_end_date=contract_end_date,
    )


def _scoped_override(
    test_user: User, departments: frozenset[str],
) -> Callable[[], Awaitable[HrAccessContext]]:
    async def _scoped() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope="department",
            department=next(iter(departments)) if departments else None,
            employee_number=test_user.employee_no,
            scoped_departments=departments,
        )
    return _scoped


async def test_kpi_counts_within_scoped_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """受限部门范围内：总人数/本月入职/本月离职口径互不串数。

    总人数与源数据表全量对齐：不做人员状态过滤（离职人员由人事在源表
    删除后经同步移出），仅软删行不计入。本月/今日离职 KPI 走离职台账
    （hr.departure_records，飞书离职人员管理表同步）而非档案状态。
    """
    dept = _rand("看板部")
    today = date.today()
    db_session.add_all([
        # 3 年前入职 · 在职 · 本科
        _mk_employee(department=dept, education="本科", hire_date=date(today.year - 3, 3, 1)),
        # 本月入职 · 在职 · 硕士
        _mk_employee(department=dept, education="硕士", hire_date=today),
        # 去年入职 · 本月离职（仍在源表内 → 计入总人数）
        _mk_employee(
            department=dept, status="离职", education="本科",
            hire_date=date(today.year - 1, 6, 1), departure_date=today,
        ),
        # 软删员工不计入任何统计
        _mk_employee(department=dept, is_deleted=True, hire_date=today),
        # 本月/今日离职（离职台账口径）
        DepartureRecord(
            name="台账离职员工", department=dept, position="操作工",
            employee_number=_rand("DEP"), offboarding_date=today,
            offboarding_type="辞职",
        ),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        summary = data["summary"]

        assert summary["total_employees"] == 3
        assert summary["new_hires_this_month"] == 1
        assert summary["departures_this_month"] == 1
        # 今日入职/离职（软删员工不计入）
        assert summary["today_hires"] == 1
        assert summary["today_departures"] == 1
        # 本月净增 = 入 - 离
        assert summary["net_growth_this_month"] == 0
        # 悬停明细名单与计数一致（姓名 + 部门，软删不计入）
        assert summary["new_hires_this_month_detail"] == [{"name": "仪表盘员工", "department": dept}]
        assert summary["today_hires_detail"] == [{"name": "仪表盘员工", "department": dept}]
        assert summary["departures_this_month_detail"] == [{"name": "台账离职员工", "department": dept}]
        assert summary["today_departures_detail"] == [{"name": "台账离职员工", "department": dept}]

        edu = {d["name"]: d["value"] for d in data["education_distribution"]}
        assert edu == {"本科": 2, "硕士": 1}
        # 部门分布同样不做状态过滤，仅软删不计
        dept_dist = {d["name"]: d["value"] for d in data["department_distribution"]}
        assert dept_dist == {dept: 3}
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_unclassified_employee_counts_in_own_department_only(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """「未分类」员工只归属未分类部门：授权其他部门看不到（新数据源无实际部门回落）。"""
    dept = _rand("归属部")
    db_session.add_all([
        _mk_employee(department="未分类"),
        _mk_employee(department="未分类"),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"]["total_employees"] == 0
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_self_only_scope_filters_by_own_number(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """self_only 只统计本人工号对应的员工。"""
    dept = _rand("本人部")
    mine = _mk_employee(department=dept)
    db_session.add_all([mine, _mk_employee(department=dept)])
    await db_session.flush()

    async def _self_only() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope="self_only",
            department=dept,
            employee_number=mine.employee_number,
        )

    app.dependency_overrides[get_hr_scope] = _self_only
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["summary"]["total_employees"] == 1
        assert data["department_distribution"] == [{"name": dept, "value": 1}]
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_department_scope_without_departments_fails_closed(
    client: AsyncClient, test_user: User,
) -> None:
    """部门范围但授权部门为空 → fail-closed 403，而不是放开成全公司数据。"""
    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset())
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 403
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_response_shape_unrestricted(client: AsyncClient) -> None:
    """不限权范围：完整结构（summary + 分布组）+ 离职对比逐月 12 条 + 年龄 4 段。"""
    res = await client.get("/api/v1/hr/dashboard/stats")
    assert res.status_code == 200, res.text
    data = res.json()["data"]

    for key in (
        "summary", "education_distribution", "department_distribution",
        "monthly_hires_by_dept", "monthly_hires", "monthly_departures",
        "monthly_departure_comparison", "departures_by_dept",
        "monthly_hires_by_category", "monthly_departures_by_category",
        "hires_by_dept_year",
        "distributions", "position_departure_top", "contract_expiry",
    ):
        assert key in data, f"缺少字段 {key}"

    for key in ("total_employees", "new_hires_this_month", "departures_this_month",
                "today_hires", "today_departures", "net_growth_this_month", "avg_tenure"):
        assert key in data["summary"], f"summary 缺少字段 {key}"

    for key in ("gender", "age", "tenure", "departure_reason", "retention"):
        assert key in data["distributions"], f"distributions 缺少字段 {key}"

    comparison = data["monthly_departure_comparison"]
    assert len(comparison) == 12
    assert {m["month"] for m in comparison} == {f"{m:02d}月" for m in range(1, 13)}
    for m in comparison:
        assert isinstance(m["last_year"], int)
        assert isinstance(m["current_year"], int)

    # 年龄分布固定 4 段（与看板设计稿对齐）
    assert [d["name"] for d in data["distributions"]["age"]] == [
        "18-25岁", "26-35岁", "36-45岁", "46岁以上",
    ]

    # 按员工性质分组的月度统计：条目含 month/category/value
    for key in ("monthly_hires_by_category", "monthly_departures_by_category"):
        for item in data[key]:
            assert set(item.keys()) >= {"month", "category", "value"}, f"{key} 条目字段不完整: {item}"

    # 年度入职各部门总量：条目含 name/value
    for item in data["hires_by_dept_year"]:
        assert set(item.keys()) >= {"name", "value"}, f"hires_by_dept_year 条目字段不完整: {item}"


async def test_monthly_by_category_grouping(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """按员工性质分组的月度入职/离职：同月不同性质分组计数，空性质归「未填写」。

    离职侧走离职台账（employee_category=员工性质快照）。
    """
    dept = _rand("性质分组部")
    today = date.today()
    db_session.add_all([
        # 本月入职 · 实习生 / 转正员工
        _mk_employee(department=dept, status_category="实习生", hire_date=today),
        _mk_employee(department=dept, status_category="转正员工", hire_date=today),
        # 本月入职 · 性质为空 → 「未填写」
        _mk_employee(department=dept, status_category=None, hire_date=today),
        # 本月离职 · 试用期（离职台账口径）
        DepartureRecord(
            name="台账性质离职", department=dept, position="操作工",
            employee_number=_rand("DEP"), offboarding_date=today,
            employee_category="试用期", offboarding_type="辞职",
        ),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        month_key = today.strftime("%Y-%m")

        hires = {(i["month"], i["category"]): i["value"] for i in data["monthly_hires_by_category"]}
        assert hires.get((month_key, "实习生")) == 1
        assert hires.get((month_key, "转正员工")) == 1
        assert hires.get((month_key, "未填写")) == 1

        departures = {(i["month"], i["category"]): i["value"] for i in data["monthly_departures_by_category"]}
        assert departures.get((month_key, "试用期")) == 1

        # 年度入职各部门总量：只统计本年度 hire_date，3 名今日入职计入、去年入职的离职员工不计
        by_dept = {i["name"]: i["value"] for i in data["hires_by_dept_year"]}
        assert by_dept.get(dept) == 3
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_contract_expiry_buckets(db_session: AsyncSession, client: AsyncClient, test_user: User) -> None:
    """合同到期预警按 30/60/90 天三档取值：各档只数自己窗口内的合同，总数进 summary。

    部门收敛后共享库数据不干扰；边界日期（today+30/+60）的归档口径有重叠，
    种数据时避开（见最终汇报的源码问题记录）。
    """
    dept = _rand("合同预警部")
    today = date.today()
    db_session.add_all([
        _mk_employee(department=dept, contract_end_date=today + timedelta(days=10)),   # 30天内
        _mk_employee(department=dept, contract_end_date=today + timedelta(days=45)),   # 31-60天
        _mk_employee(department=dept, contract_end_date=today + timedelta(days=75)),   # 61-90天
        # 90 天外的合同不进任何一档
        _mk_employee(department=dept, contract_end_date=today + timedelta(days=120)),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        buckets = {b["name"]: b["value"] for b in data["contract_expiry"]}
        assert buckets == {"30天内": 1, "31-60天": 1, "61-90天": 1}
        assert data["summary"]["contract_expiry_90"] == 3
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_distribution_gender(db_session: AsyncSession, client: AsyncClient, test_user: User) -> None:
    """distributions 的性别分布按部门精确取值；未填写性别的员工归「未知」。"""
    dept = _rand("性别分布部")
    db_session.add_all([
        _mk_employee(department=dept, gender="男"),
        _mk_employee(department=dept, gender="男"),
        _mk_employee(department=dept, gender="女"),
        _mk_employee(department=dept, gender=None),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        gender = {d["name"]: d["value"] for d in res.json()["data"]["distributions"]["gender"]}
        assert gender == {"男": 2, "女": 1, "未知": 1}
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_distribution_tenure_buckets(db_session: AsyncSession, client: AsyncClient, test_user: User) -> None:
    """入职时长（司龄）分布按入职日期七档取值，档位窗口按自然年近似切分。"""
    dept = _rand("司龄分布部")
    cy = date.today().year
    db_session.add_all([
        _mk_employee(department=dept, hire_date=date.today()),            # 不足1年
        _mk_employee(department=dept, hire_date=date(cy - 1, 6, 1)),      # 1~3年
        _mk_employee(department=dept, hire_date=date(cy - 4, 6, 1)),      # 3~5年
        _mk_employee(department=dept, hire_date=date(cy - 6, 6, 1)),      # 5~10年
        _mk_employee(department=dept, hire_date=date(cy - 12, 6, 1)),     # 10~15年
        _mk_employee(department=dept, hire_date=date(cy - 17, 6, 1)),     # 15~20年
        _mk_employee(department=dept, hire_date=date(cy - 25, 6, 1)),     # 20年以上
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        tenure = {d["name"]: d["value"] for d in res.json()["data"]["distributions"]["tenure"]}
        assert tenure == {
            "不足1年": 1, "1~3年": 1, "3~5年": 1, "5~10年": 1,
            "10~15年": 1, "15~20年": 1, "20年以上": 1,
        }
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_retention_rates(db_session: AsyncSession, client: AsyncClient, test_user: User) -> None:
    """新员工 3/6 个月留存率：分母=入职满 N 个月的人，满期时仍在职（未离职或满 90/180 天后才走）算留存。

    边界与月按 30 天近似：恰好满 90/180 天入职的人计入分母；满期前离职的不留存；
    入职未满期的（今天入职）不进任何一档。
    """
    dept = _rand("留存率部")
    today = date.today()
    at_3m = today - timedelta(days=90)
    at_6m = today - timedelta(days=180)
    db_session.add_all([
        # 3 个月档：一个留到今天、一个第 10 天就走 → 3 个月留存率 50%
        _mk_employee(department=dept, hire_date=at_3m),
        _mk_employee(department=dept, hire_date=at_3m, departure_date=at_3m + timedelta(days=10)),
        # 6 个月档：一个留到今天、一个满 30 天就走 → 6 个月留存率 50%
        _mk_employee(department=dept, hire_date=at_6m),
        _mk_employee(department=dept, hire_date=at_6m, departure_date=at_6m + timedelta(days=30)),
        # 入职未满期：不进留存分母（挡住「分母=全部门」的错误口径）
        _mk_employee(department=dept, hire_date=today),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped_override(test_user, frozenset({dept}))
    try:
        res = await client.get("/api/v1/hr/dashboard/stats")
        assert res.status_code == 200, res.text
        retention = {d["name"]: d["value"] for d in res.json()["data"]["distributions"]["retention"]}
        assert retention == {"3个月留存率(%)": 50.0, "6个月留存率(%)": 50.0}
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)

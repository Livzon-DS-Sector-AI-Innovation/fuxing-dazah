"""入职台账列表（/onboarding-records）的数据范围后置过滤 — 业务规则测试。

台账视图数据源=员工档案。数据范围收敛口径：
- 单部门：SQL 层按部门过滤；
- 多部门：service 不过滤，路由按授权部门集合后置过滤（分页前收敛由多部门分支保证）；
- 仅本人（self_only）：按登录人工号精确收敛到本人记录；
- 台账来源映射：台账表有系统内入职流程记录时按工号带出来源，无记录显示「员工档案」口径（source 为空）。
"""

from datetime import date

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.models import Employee, OnboardingRecord
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import use_scope


def _employee(number: str, name: str, department: str, *, status: str = "在职") -> Employee:
    return Employee(
        employee_number=number, name=name, department=department,
        position="操作工", status=status, hire_date=date(2026, 3, 1),
    )


async def test_single_department_scope_sees_only_own_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """单部门范围：只返回授权部门的员工台账，授权外部门不可见。"""
    tag = _rand("SCOPE1")
    in_dept, out_dept = _rand("授权部"), _rand("外部部")
    db_session.add_all([
        _employee(_rand("IN1"), f"单部门内{tag}", in_dept),
        _employee(_rand("OUT1"), f"单部门外{tag}", out_dept),
    ])
    await db_session.flush()

    use_scope(app, test_user, frozenset({in_dept}))
    resp = await client.get("/api/v1/hr/onboarding-records", params={"keyword": tag})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["meta"]["total"] == 1
    assert body["data"][0]["department"] == in_dept


async def test_multi_department_scope_post_filters(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """多部门范围：SQL 不过滤、路由按授权部门集合后置过滤——只保留授权部门的行，
    授权外部门即使命中关键词也被剔除。"""
    tag = _rand("SCOPE2")
    dept_a, dept_b, dept_c = _rand("授权甲部"), _rand("授权乙部"), _rand("外部部")
    db_session.add_all([
        _employee(_rand("MA"), f"多部门甲{tag}", dept_a),
        _employee(_rand("MB"), f"多部门乙{tag}", dept_b),
        _employee(_rand("MC"), f"多部门外{tag}", dept_c),
    ])
    await db_session.flush()

    use_scope(app, test_user, frozenset({dept_a, dept_b}))
    resp = await client.get("/api/v1/hr/onboarding-records", params={"keyword": tag})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["meta"]["total"] == 2
    assert {r["department"] for r in body["data"]} == {dept_a, dept_b}


async def test_self_only_scope_restricted_to_own_records(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """仅本人范围：按登录人工号精确收敛——只看得见本人（同工号员工）的台账，
    别人的记录即使同部门同关键词也不可见。"""
    own_number = test_user.employee_no  # 登录人工号反查员工档案
    assert own_number is not None
    tag = _rand("SCOPE3")
    db_session.add_all([
        _employee(own_number, f"本人记录{tag}", "本人部"),
        _employee(_rand("OTHER"), f"他人记录{tag}", "本人部"),
    ])
    await db_session.flush()

    use_scope(app, test_user, frozenset(), data_scope="self_only")
    resp = await client.get("/api/v1/hr/onboarding-records", params={"keyword": tag})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["meta"]["total"] == 1
    assert body["data"][0]["employee_number"] == own_number


async def test_source_mapped_when_onboarding_record_has_source(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """台账来源映射：员工工号在台账表有带来源的系统内入职记录 → 行内带出来源；
    没有台账记录的（飞书同步档案）source 为空。"""
    tag = _rand("SRCMAP")
    with_source, without_source = _rand("SRC1"), _rand("SRC2")
    db_session.add_all([
        _employee(with_source, f"有来源{tag}", "来源部"),
        _employee(without_source, f"无来源{tag}", "来源部"),
        OnboardingRecord(
            employee_number=with_source, name=f"有来源{tag}", department="来源部",
            position="操作工", hire_date=date(2026, 3, 1), source="招聘入职",
        ),
    ])
    await db_session.flush()

    resp = await client.get("/api/v1/hr/onboarding-records", params={"keyword": tag})
    assert resp.status_code == 200, resp.text
    rows = {r["employee_number"]: r for r in resp.json()["data"]}
    assert rows[with_source]["source"] == "招聘入职"
    assert rows[without_source]["source"] is None

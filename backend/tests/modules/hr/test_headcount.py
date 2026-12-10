"""编制对账（GET /api/v1/hr/headcount/plans）— 业务规则测试。

覆盖：定编 vs 实际在编的统计口径（在编=未离职，离职不计）、
部门名精确→归一化兜底匹配（全半角括号/空白/大小写）、
匹配不上的部门进 unmatched_departments 提示核对、
岗位明细原文的「岗位×N」解析（×/x/X/* 与中英文分号，无法解析的保留原样）、
受限数据范围只看授权部门。
"""

from datetime import date

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, HeadcountPlan
from app.modules.hr.service.headcount import _normalize_department, _parse_positions
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import use_scope


def _employee(db: AsyncSession, department: str, *, status: str = "在职") -> None:
    db.add(Employee(
        employee_number=_rand("HC"), name=_rand("编制员工"), department=department,
        position="操作工", status=status, hire_date=date(2026, 1, 1),
    ))


# ─── 纯函数：岗位明细解析与部门名归一 ───


def test_parse_positions_supports_all_multiplier_marks() -> None:
    """「岗位×N」解析支持 ×/x/X/* 四种乘号与中英文分号混用；空白片段跳过。"""
    items = _parse_positions("操作工×3; 班长x2；检验员X1；维修工*4")
    assert items == [
        {"name": "操作工", "count": 3},
        {"name": "班长", "count": 2},
        {"name": "检验员", "count": 1},
        {"name": "维修工", "count": 4},
    ]


def test_parse_positions_keeps_unparseable_fragment_as_is() -> None:
    """没写「×数量」的片段原样保留、数量为 None（前端显示原文供人工核对），不丢也不猜。"""
    items = _parse_positions("经理×1; 值班（轮岗）")
    assert items == [
        {"name": "经理", "count": 1},
        {"name": "值班（轮岗）", "count": None},
    ]
    assert _parse_positions("") == []
    assert _parse_positions(None) == []


def test_normalize_department_variants_collapse_to_one_key() -> None:
    """部门名归一：全角括号→半角、去首尾和内部空白（含全角）、统一小写，
    定编表与员工表的写法差异不影响匹配。"""
    assert _normalize_department("质量保证部（QA部）") == _normalize_department("质量保证部(QA部)")
    assert _normalize_department(" 生产 部 ") == _normalize_department("生产部")
    assert _normalize_department("QA部") == _normalize_department("qa部")


# ─── 列表接口：统计口径与匹配 ───


async def test_plans_compute_actual_vacancy_and_matching(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """编制对账口径：实际在编=该部门未离职员工数（离职不计），缺口=定编-在编；
    部门名精确或归一化后能对上员工表 → matched=true；对不上 → unmatched_departments。"""
    exact_dept = _rand("精确部")
    variant_plan_dept = f"{_rand('全角部')}（QA）"
    variant_emp_dept = variant_plan_dept.replace("（", "(").replace("）", ")") + " "
    unknown_dept = _rand("幽灵部")

    db_session.add_all([
        HeadcountPlan(department=exact_dept, department_quota=3, position_detail="操作工×3"),
        HeadcountPlan(department=variant_plan_dept, department_quota=2, position_detail="班长×2"),
        HeadcountPlan(department=unknown_dept, department_quota=5, position_detail="待补"),
    ])
    _employee(db_session, exact_dept, status="在职")
    _employee(db_session, exact_dept, status="离职")  # 离职不计入在编
    _employee(db_session, variant_emp_dept, status="试用期")  # 非离职均计入
    await db_session.flush()

    resp = await client.get("/api/v1/hr/headcount/plans")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]

    rows = {p["department"]: p for p in data["plans"]}
    exact = rows[exact_dept]
    assert exact["department_quota"] == 3
    assert exact["actual_count"] == 1  # 两名员工里离职那名不计入在编
    assert exact["vacancy"] == 2
    assert exact["matched"] is True
    assert exact["positions"] == [{"name": "操作工", "count": 3}]

    variant = rows[variant_plan_dept]
    assert variant["matched"] is True  # 全角括号/空白差异经归一化兜底对上
    assert variant["actual_count"] == 1
    assert variant["vacancy"] == 1

    ghost = rows[unknown_dept]
    assert ghost["matched"] is False
    assert ghost["actual_count"] == 0
    assert ghost["vacancy"] == 5
    assert unknown_dept in data["summary"]["unmatched_departments"]
    assert exact_dept not in data["summary"]["unmatched_departments"]


async def test_plans_scoped_to_authorized_departments(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """数据范围受限：编制一览只返回授权部门的计划（与员工档案口径一致）。"""
    from app.main import app

    in_scope, out_scope = _rand("授权编制部"), _rand("外部编制部")
    db_session.add_all([
        HeadcountPlan(department=in_scope, department_quota=4, position_detail="操作工×4"),
        HeadcountPlan(department=out_scope, department_quota=6, position_detail="班长×6"),
    ])
    _employee(db_session, in_scope)
    await db_session.flush()

    use_scope(app, test_user, frozenset({in_scope}))
    resp = await client.get("/api/v1/hr/headcount/plans")
    assert resp.status_code == 200, resp.text
    departments = {p["department"] for p in resp.json()["data"]["plans"]}
    assert departments == {in_scope}

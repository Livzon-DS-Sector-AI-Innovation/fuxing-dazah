"""部门数据权限的「可管理内容」（hr.user_department_access.scopes）。

一条授权 = 某人 + 某部门 + 可管理内容。没选内容 = 全部（和改动前一样）；选了内容，
这个部门只在勾选的功能里生效。培训人员名单是基础项，任何授权都生效——
资料下载、培训台账、培训通知、厂级培训这些页面选人都走名单接口。
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import (
    _HR_PATH_PERMISSIONS,
    _resolve_scoped_departments,
    get_hr_scope,
)
from app.modules.hr.grant_scopes import (
    _PATH_SCOPES,
    GRANT_SCOPES,
    ROSTER_SCOPE,
    grant_covers_scopes,
    grant_scope_for_path,
)
from app.modules.hr.models import (
    AnnualTrainingPlan,
    HrUserDepartmentAccess,
    SopTrainingEntry,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand

_HR = "/api/v1/hr"
_GRANTS = f"{_HR}/user-department-access"


# ─── 路径归类 ───


@pytest.mark.parametrize(("path", "expected"), [
    # 培训人员名单（基础项）
    (f"{_HR}/employee-sync/training-roster", ROSTER_SCOPE),
    (f"{_HR}/employee-sync/training-roster/export", ROSTER_SCOPE),
    (f"{_HR}/employee-sync/training-roster/E001", ROSTER_SCOPE),
    (f"{_HR}/dept-training-personnel/upload", ROSTER_SCOPE),
    (f"{_HR}/employees/training-candidates", ROSTER_SCOPE),
    (f"{_HR}/roster", ROSTER_SCOPE),
    (f"{_HR}/training-registration", ROSTER_SCOPE),
    # 年度培训计划
    (f"{_HR}/annual-training-plans", "annual_plan"),
    (f"{_HR}/annual-training-plans/upload", "annual_plan"),
    (f"{_HR}/annual-plan-items", "annual_plan"),
    # 厂级培训：批次操作以 /roster/ 开头，不被名单那条结尾锚定的规则截走
    (f"{_HR}/factory-training/batches/x/roster/refresh", "factory_training"),
    (f"{_HR}/factory-training", "factory_training"),
    # 培训台账：个人台账页的表头随台账，不随名单；年度总结按台账切分、入口也在台账页
    (f"{_HR}/training-ledgers/person", "training_ledger"),
    (f"{_HR}/training-ledgers", "training_ledger"),
    (f"{_HR}/training-annual-summary/export", "training_ledger"),
    (f"{_HR}/ledger-import/training/precheck", "training_ledger"),
    # SOP 培训与目录（2026-12-22：岗位目录与文件板块拆成两项可管理内容）
    (f"{_HR}/sop-training-entries", "sop_training"),
    (f"{_HR}/sop-training-records/dept-trainers", "sop_training"),
    (f"{_HR}/sop-catalog/directory", "sop_position"),
    (f"{_HR}/sop-catalog", "sop_catalog"),
    (f"{_HR}/position-trainings", "sop_position"),
    # 培训文档：挂在员工路径下，排在泛化的 /employees 之前
    (f"{_HR}/employees/x/training-record", "training_document"),
    (f"{_HR}/employees/x/prejob-training-plan", "training_document"),
    (f"{_HR}/training-notification", "training_document"),
    (f"{_HR}/training-evaluations/export-admin", "training_document"),
    # 考核与试卷
    (f"{_HR}/qa-assessments", "assessment"),
    (f"{_HR}/exam-papers", "assessment"),
    (f"{_HR}/question-bank", "assessment"),
    # 内训师台账
    (f"{_HR}/trainers", "trainers"),
    # 员工档案
    (f"{_HR}/employees", "employee_profile"),
    (f"{_HR}/employees/x/certificates", "employee_profile"),
    (f"{_HR}/certificates", "employee_profile"),
    (f"{_HR}/transfers", "employee_profile"),
    (f"{_HR}/dashboard/stats", "employee_profile"),
    # 没列出来的人事功能：不归类，选了内容的授权在这里不生效
    (f"{_HR}/onboarding-records", None),
    (f"{_HR}/departure-records/00000000-0000-0000-0000-000000000000/certificate", None),
    (f"{_HR}/labor-contracts", None),
    (f"{_HR}/candidates", None),
    (f"{_HR}/title/activities", None),
    (f"{_HR}/headcount/plans", None),
    (f"{_HR}/incidents", None),
    (f"{_HR}/hr/departments", None),
    (f"{_HR}/user-department-access", None),
])
def test_grant_scope_for_path(path: str, expected: str | None) -> None:
    """请求路径归到哪项功能：具体路径不被泛化规则遮住，没列出来的人事功能不归类。"""
    assert grant_scope_for_path(path) == expected


def test_catalog_and_path_table_agree() -> None:
    """目录里的每一项都有接口归进来，归类表也没写目录外的取值（基础项除外）：
    以后加内容忘了归类，或归类写了不存在的 key，在这里拦住。"""
    catalog_keys = {s.key for s in GRANT_SCOPES}
    path_keys = {key for _, key in _PATH_SCOPES} - {ROSTER_SCOPE}

    assert path_keys == catalog_keys


@pytest.mark.parametrize(("scopes", "scope_key", "expected"), [
    # 没选内容：任何功能都生效
    (None, None, True),
    (None, "annual_plan", True),
    # 选了内容：没归类的功能不生效
    (["annual_plan"], None, False),
    (["annual_plan"], "annual_plan", True),
    (["annual_plan"], "training_ledger", False),
    # 名单是基础项，恒生效
    (["training_ledger"], ROSTER_SCOPE, True),
    # 岗位目录 2026-12-22 从「SOP 目录」拆出：只勾岗位目录覆盖岗位、不覆盖板块；
    # 存量勾了 sop_catalog 的全量授权继续覆盖岗位目录
    (["sop_position"], "sop_position", True),
    (["sop_position"], "sop_catalog", False),
    (["sop_catalog"], "sop_position", True),
    (["sop_catalog"], "sop_catalog", True),
])
def test_grant_covers_scopes(
    scopes: list[str] | None, scope_key: str | None, expected: bool,
) -> None:
    """一条授权在某项功能上生不生效的判定矩阵。"""
    assert grant_covers_scopes(scopes, scope_key) is expected


# ─── 授权部门合并 ───


@pytest.mark.asyncio
async def test_resolve_scoped_departments_follows_scope_key(
    db_session: AsyncSession, test_user: User,
) -> None:
    """三种授权（不限 / 仅台账 / 仅年度计划）在不同功能上的生效矩阵；本人部门恒在，
    本人部门解析不出来时只剩授权里勾了的部门。"""
    own, full, ledger, plan = (_rand(n) for n in ("本部门", "全部部", "台账部", "计划部"))
    db_session.add_all([
        HrUserDepartmentAccess(user_id=test_user.id, department=full, scopes=None),
        HrUserDepartmentAccess(user_id=test_user.id, department=ledger, scopes=["training_ledger"]),
        HrUserDepartmentAccess(user_id=test_user.id, department=plan, scopes=["annual_plan"]),
    ])
    await db_session.flush()

    async def scoped(department: str | None, scope_key: str | None) -> set[str]:
        departments, _varieties, _named = await _resolve_scoped_departments(
            db_session, test_user, department, scope_key,
        )
        return set(departments)

    # 培训人员名单：所有授权部门都在
    assert await scoped(own, ROSTER_SCOPE) == {own, full, ledger, plan}
    # 没归类的功能：只有「全部内容」的授权生效
    assert await scoped(own, None) == {own, full}
    assert await scoped(own, "training_ledger") == {own, full, ledger}
    assert await scoped(own, "annual_plan") == {own, full, plan}
    assert await scoped(None, "annual_plan") == {full, plan}


# ─── 真实依赖下的接口范围 ───


@contextmanager
def _as_department_scoped_user(test_user: User) -> Iterator[None]:
    """让请求走真实的数据范围依赖：登录人是 test_user、数据范围限本部门。"""

    # 打在类上会按实例方法绑定，第一个参数是仓储实例本身
    async def _department_scope(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        return "department"

    async def _current_user(request: object, db: object = None, settings: object = None) -> User:
        return test_user

    # 夹具默认把 get_hr_scope 换成全量范围；这里要用真实的，才看得出授权部门是按功能过滤的
    # （真实的 get_hr_scope 自己解析登录人，一并替换成测试用户；夹具收尾会清掉覆盖，不用还原）
    app.dependency_overrides.pop(get_hr_scope, None)
    with (
        patch(
            "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
            new=_department_scope,
        ),
        patch("app.platform.identity.deps.get_current_user", new=_current_user),
    ):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize(("scopes", "plan_visible", "entry_visible"), [
    # 没选内容 = 全部，和改动前一样
    (None, True, True),
    # 只开了年度培训计划
    (["annual_plan"], True, False),
    # 只开了 SOP 培训
    (["sop_training"], False, True),
    # 两项都没开
    (["training_ledger"], False, False),
])
async def test_granted_department_shows_only_in_granted_scopes(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
    scopes: list[str] | None, plan_visible: bool, entry_visible: bool,
) -> None:
    """部门范围的培训管理员打开各个页面：授权部门在名单里恒可见（基础项），
    在年度培训计划和 SOP 二级表里只在勾选时出现，没勾时详情 403。"""
    own, granted, unrelated = (_rand(n) for n in ("本部门", "授权部", "无关部"))
    test_user.department = own
    granted_plan = AnnualTrainingPlan(year=2031, department=granted, status="已确认")
    unrelated_plan = AnnualTrainingPlan(year=2031, department=unrelated, status="已确认")
    granted_entry = SopTrainingEntry(department=granted)
    unrelated_entry = SopTrainingEntry(department=unrelated)
    db_session.add_all([
        HrUserDepartmentAccess(user_id=test_user.id, department=granted, scopes=scopes),
        granted_plan, unrelated_plan, granted_entry, unrelated_entry,
    ])
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        # 培训人员名单（基础项）：授权部门始终在可见范围里
        meta = (await client.get(f"{_HR}/employee-sync/training-roster/departments")).json()["meta"]
        assert meta["scoped_departments"] == sorted([own, granted])

        plans = (await client.get(f"{_HR}/annual-training-plans")).json()["data"]
        plan_departments = {p["department"] for p in plans}
        assert (granted in plan_departments) is plan_visible
        assert unrelated not in plan_departments

        res = await client.get(f"{_HR}/annual-training-plans/{granted_plan.id}")
        assert res.status_code == (200 if plan_visible else 403), res.text

        entries = (await client.get(f"{_HR}/sop-training-entries")).json()["data"]
        entry_departments = {e["department"] for e in entries}
        assert (granted in entry_departments) is entry_visible
        assert unrelated not in entry_departments


# ─── 授权接口 ───


def _first_matched_permission(path: str, method: str) -> object:
    """复刻路由门禁的取码逻辑：子串匹配、首条命中即止。"""
    import re

    for pattern, val in _HR_PATH_PERMISSIONS:
        if re.search(pattern, path):
            if isinstance(val, dict):
                return val.get(method) or val.get("*")
            return val
    return None


@pytest.mark.asyncio
async def test_create_grant_with_scopes_round_trips(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """添加授权时带「可管理内容」：去重保序后入库，列表原样带回，并把目录放在 meta 里给设置页用。"""
    dept = _rand("授权部")
    res = await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": dept,
        "scopes": ["training_ledger", "annual_plan", "training_ledger"],
    })
    assert res.status_code == 201, res.text

    body = (await client.get(f"{_GRANTS}?page_size=200")).json()
    mine = [r for r in body["data"] if r["user_id"] == str(test_user.id) and r["department"] == dept]
    assert len(mine) == 1
    assert mine[0]["scopes"] == ["training_ledger", "annual_plan"]

    # 目录随列表下发；分页信息照旧
    assert [s["key"] for s in body["meta"]["grant_scopes"]] == [s.key for s in GRANT_SCOPES]
    assert {"page", "page_size", "total"} <= set(body["meta"])


@pytest.mark.asyncio
async def test_create_grant_without_scopes_means_all(
    client: AsyncClient, test_user: User,
) -> None:
    """不传或传空的可管理内容都等于「全部内容」，列表回空数组。"""
    cases: tuple[list[str] | None, ...] = (None, [])
    for payload_scopes in cases:
        dept = _rand("授权部")
        payload: dict[str, object] = {"user_id": str(test_user.id), "department": dept}
        if payload_scopes is not None:
            payload["scopes"] = payload_scopes
        res = await client.post(_GRANTS, json=payload)
        assert res.status_code == 201, res.text

        rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
        mine = [r for r in rows if r["user_id"] == str(test_user.id) and r["department"] == dept]
        assert mine[0]["scopes"] == []


@pytest.mark.asyncio
async def test_create_grant_rejects_unknown_scope(client: AsyncClient, test_user: User) -> None:
    """可管理内容不在目录里：整条授权不落库，报 400。"""
    res = await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": _rand("授权部"),
        "scopes": ["annual_plan", "not_a_scope"],
    })
    assert res.status_code == 400, res.text


@pytest.mark.asyncio
async def test_update_grant_scopes(client: AsyncClient, test_user: User) -> None:
    """已有授权可以直接改内容：改成勾选、改回全部都生效，列表同步。"""
    dept = _rand("授权部")
    await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": dept, "scopes": ["training_ledger"],
    })
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    grant_id = next(r["id"] for r in rows if r["user_id"] == str(test_user.id) and r["department"] == dept)

    res = await client.put(f"{_GRANTS}/{grant_id}", json={"scopes": ["annual_plan", "sop_training"]})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["scopes"] == ["annual_plan", "sop_training"]

    res = await client.put(f"{_GRANTS}/{grant_id}", json={"scopes": []})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["scopes"] == []

    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    assert next(r["scopes"] for r in rows if r["id"] == grant_id) == []


@pytest.mark.asyncio
async def test_update_grant_scopes_errors(client: AsyncClient) -> None:
    """改内容时授权不存在报 404，可管理内容不在目录里报 400。"""
    assert (await client.put(
        f"{_GRANTS}/{uuid.uuid4()}", json={"scopes": ["annual_plan"]},
    )).status_code == 404
    # 路径上的 id 任意：先过入参校验还是先查记录，两种顺序都不该是 200
    assert (await client.put(
        f"{_GRANTS}/{uuid.uuid4()}", json={"scopes": ["not_a_scope"]},
    )).status_code in (400, 404)


@pytest.mark.asyncio
async def test_update_grant_requires_settings_permission(client: AsyncClient) -> None:
    """没有系统配置权限的人改不了授权：修改接口在路由门禁上登记的就是系统配置权限。"""

    async def _training_only(user_id: str, db: object) -> set[str]:
        return {"hr:training:read"}

    assert _first_matched_permission(f"{_GRANTS}/x", "PUT") == "hr:settings:manage"
    with patch("app.platform.permission.deps.get_user_permissions", new=_training_only):
        res = await client.put(f"{_GRANTS}/{uuid.uuid4()}", json={"scopes": []})
    assert res.status_code == 403, res.text

"""纯培训角色撑得起培训页面，且读不到「人员管理」（培训管理员可以不看人员管理）。

业务背景：培训管理员这个角色只该有培训类权限，侧边栏不该出现「人员管理」。但培训页面
此前有几处读接口挂在人事权限下——培训通知的品种筛选、培训人员名单的人员分类清单与
分类人员（只认「查看员工档案」）、新员工入职培训的入职年份选项（只认「查看入职台账」）。
为了这几处能用在，角色上只能把档案 / 入职的读权限也勾上，结果侧边栏亮出整个「人员管理」。

这组用例盯三件事：
一、只勾培训权限的角色，培训页面要用的接口都读得到（不用为了它们去勾人事权限）；
二、同一个角色读人员管理页面的接口一律 403——屏蔽落在接口上，不只是菜单里看不见；
三、放开只给培训查看：既没有档案权限也没有培训权限的角色照旧进不来。

共享开发库里有真实名单，人员、部门、品种、分类名全部用随机值隔离，断言只围绕自己造的数据。
"""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import (
    Employee,
    EmployeeClassification,
    EmployeeTag,
    HrUserDepartmentAccess,
    TrainingLedger,
    TrainingRosterProfile,
    TransferRecord,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand

_HR = "/api/v1/hr"
_VARIETIES = f"{_HR}/employee-varieties"
_CLASSIFICATIONS = f"{_HR}/employee-classifications"
_CANDIDATES = f"{_HR}/employees/training-candidates"

# 培训管理员该有的样子：只有培训类权限
_TRAINING_ROLE = frozenset({"hr:training:read", "hr:training:manage", "hr:trainer:read"})


def _as_role(perms: set[str]) -> AbstractContextManager[MagicMock | AsyncMock]:
    """把当前用户临时换成只有这些权限码的角色（with 内生效）。"""

    async def _perms(user_id: str, db: object) -> set[str]:
        return set(perms)

    return patch("app.platform.permission.deps.get_user_permissions", new=_perms)


def _scoped(test_user: User, departments: frozenset[str]) -> Callable[[], Awaitable[HrAccessContext]]:
    """把当前用户的数据范围限成这几个部门。"""

    async def _override() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope="department",
            department=next(iter(departments)),
            employee_number=test_user.employee_no,
            scoped_departments=departments,
        )

    return _override


@contextmanager
def _real_scope(test_user: User) -> Iterator[None]:
    """让请求走真正的 get_hr_scope（夹具默认把它换成了全量范围），用完把覆盖赋回去。

    真正的 get_hr_scope 自己解析登录人、自己算范围：登录人指定成测试用户，范围按只有培训权限的
    角色算——按档案资源算不出角色（培训角色没有档案权限），实际会落到「仅本人」。
    """
    default_scope = app.dependency_overrides[get_hr_scope]
    app.dependency_overrides.pop(get_hr_scope, None)

    async def _current_user(request: object, db: object = None, settings: object = None) -> User:
        return test_user

    # 替换的是类上的方法：按实例方法绑定，第一个参数是仓储实例本身
    async def _self_only(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        return "self_only"

    try:
        with (
            patch("app.platform.identity.deps.get_current_user", new=_current_user),
            patch(
                "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
                new=_self_only,
            ),
        ):
            yield
    finally:
        app.dependency_overrides[get_hr_scope] = default_scope


async def _add_person(
    db_session: AsyncSession, *, department: str, hire_date: date,
    variety: str | None = None,
) -> tuple[Employee, TrainingRosterProfile]:
    """造一个档案与名单都在的人（异动记录按档案主键关联，所以两边都要有）。"""
    number, name = _rand("TRN"), _rand("培训角色人")
    employee = Employee(
        employee_number=number, name=name, department=department,
        position="操作工", status="在职", hire_date=hire_date,
    )
    profile = TrainingRosterProfile(
        employee_number=number, name=name, department=department,
        position="操作工", status="在职", hire_date=hire_date, variety=variety,
    )
    db_session.add_all([employee, profile])
    await db_session.flush()
    return employee, profile


# ─── 一、培训页面要用的接口，只凭培训权限就读得到 ───


@pytest.mark.asyncio
async def test_training_role_loads_varieties_and_classifications_without_profile_permission(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：只勾培训权限的角色，培训通知的品种筛选和培训人员名单的人员分类都读得到——
    以前这两个接口只认「查看员工档案」，角色为了它们勾上档案读权限，侧边栏就亮出「人员管理」。"""
    department, variety, class_name = _rand("品种部"), _rand("品种"), _rand("培训分类")
    _, person = await _add_person(db_session, department=department, hire_date=date(2024, 3, 1), variety=variety)
    # 分类清单按创建人隔离，创建人写当前登录人
    creator = test_user.name
    classification = EmployeeClassification(name=class_name, created_by=creator)
    db_session.add(classification)
    db_session.add(EmployeeTag(
        employee_number=person.employee_number, tag_name=class_name, created_by=creator,
    ))
    await db_session.flush()

    with _as_role(set(_TRAINING_ROLE)):
        res = await client.get(_VARIETIES, params={"department": department})
        assert res.status_code == 200, res.text
        assert variety in res.json()["data"]

        res = await client.get(_CLASSIFICATIONS)
        assert res.status_code == 200, res.text
        mine = [c for c in res.json()["data"] if c["name"] == class_name]
        assert len(mine) == 1 and mine[0]["count"] == 1

        res = await client.get(f"{_CLASSIFICATIONS}/{mine[0]['id']}/members")
        assert res.status_code == 200, res.text
        assert [m["employee_number"] for m in res.json()["data"]] == [person.employee_number]


@pytest.mark.asyncio
async def test_department_scoped_training_role_passes_scope_check_on_these_reads(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：范围受限、只有培训权限的培训管理员，读分类清单不被数据范围拦成 403。
    这两个接口不按部门收敛（分类按创建人隔离、品种是名单口径），范围解析成什么都不该报错。
    走的是真正的 get_hr_scope：培训角色没有档案权限，按档案资源算不出范围、落到「仅本人」，
    清单照样读得到自己建的分类。"""
    class_name = _rand("范围外分类")
    db_session.add(EmployeeClassification(name=class_name, created_by=test_user.name))
    await db_session.flush()
    test_user.department = _rand("本部门")

    with _as_role({"hr:training:read"}), _real_scope(test_user):
        res = await client.get(_CLASSIFICATIONS)
        assert res.status_code == 200, res.text
        assert class_name in [c["name"] for c in res.json()["data"]]

        res = await client.get(_VARIETIES, params={"department": _rand("任意部")})
        assert res.status_code == 200, res.text


@pytest.mark.asyncio
async def test_training_candidates_carry_year_options(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：新员工入职培训的年份下拉读候选人接口自己带出的 meta.years，不用另调入职台账
    的筛选选项（那个接口要入职台账读权限，纯培训角色拿不到，年份只剩今年）。
    选项 = 数据范围内候选人的入职年份 ∪ 最近异动年份，降序去重；勾了「显示已完成」才含已完成的人；
    范围外部门的人不贡献年份；每个选项选了都查得出人——筛了年份 / 关键字之后选项也不塌缩。"""
    own, other = _rand("年份本部"), _rand("年份外部")
    # 2019 年入职、无异动
    await _add_person(db_session, department=own, hire_date=date(2019, 3, 1))
    # 老员工 2015 年入职、2024 年转岗：按 2024 这个异动年份重训
    transferred, _ = await _add_person(db_session, department=own, hire_date=date(2015, 7, 1))
    db_session.add(TransferRecord(
        employee_id=transferred.id, transfer_type="转岗",
        from_department=own, to_department=own, effective_date=date(2024, 5, 1),
    ))
    # 2023 年入职但已完成入职培训：默认不在候选人里，年份也不该出现
    done, _ = await _add_person(db_session, department=own, hire_date=date(2023, 8, 1))
    db_session.add(TrainingLedger(
        employee_number=done.employee_number, training_date=date.today(),
        training_subject="入职培训", source_type=TrainingLedger.SOURCE_PREJOB_EXPORT,
    ))
    # 范围外部门 2010 年入职的人
    await _add_person(db_session, department=other, hire_date=date(2010, 1, 1))
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped(test_user, frozenset({own}))
    with _as_role({"hr:training:read"}):
        res = await client.get(_CANDIDATES)
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["years"] == [2024, 2019, 2015]

        # 勾上「显示已完成」后，已完成的人的年份才进选项
        res = await client.get(_CANDIDATES, params={"include_completed": "true"})
        assert res.json()["meta"]["years"] == [2024, 2023, 2019, 2015]

        # 筛了年份 / 关键字，选项还是完整的一份
        res = await client.get(_CANDIDATES, params={"year": 2019})
        assert res.json()["meta"]["years"] == [2024, 2019, 2015]
        res = await client.get(_CANDIDATES, params={"keyword": transferred.name})
        assert res.json()["meta"]["years"] == [2024, 2019, 2015]

        for year in (2024, 2019, 2015):
            res = await client.get(_CANDIDATES, params={"year": year})
            assert res.status_code == 200 and res.json()["data"], f"{year} 年在选项里却查不出人"


@pytest.mark.asyncio
async def test_variety_and_classification_reads_still_need_profile_or_training_permission(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：放开只给培训查看——既没有档案权限也没有培训权限的角色（如只管内训师的）
    照旧 403；只有档案读权限的人不受影响，照旧读得到。"""
    class_name = _rand("既有分类")
    db_session.add(EmployeeClassification(name=class_name, created_by=test_user.name))
    await db_session.flush()

    with _as_role({"hr:trainer:read"}):
        for url in (_VARIETIES, _CLASSIFICATIONS):
            res = await client.get(url, params={"department": "任意"})
            assert res.status_code == 403, f"{url} → {res.text[:200]}"

    with _as_role({"hr:profile:read"}):
        res = await client.get(_CLASSIFICATIONS)
        assert res.status_code == 200, res.text
        assert class_name in [c["name"] for c in res.json()["data"]]


# ─── 二、同一个角色读不到「人员管理」 ───


# 「人员管理」八个页面进页面后调的读接口，以及这些页面上的写操作
_PERSONNEL_PAGES: tuple[tuple[str, str], ...] = (
    # 员工档案 / 编制管理 / 通知记录 / 人事看板
    ("GET", f"{_HR}/employees"),
    ("GET", f"{_HR}/employees/export"),
    ("GET", f"{_HR}/employees/by-number/000000"),
    ("POST", f"{_HR}/employees"),
    ("PUT", f"{_HR}/employees/00000000-0000-0000-0000-000000000000"),
    ("GET", f"{_HR}/headcount/plans"),
    ("GET", f"{_HR}/notification-logs"),
    ("GET", f"{_HR}/dashboard/stats"),
    ("GET", f"{_HR}/transfers"),
    # 劳动合同
    ("GET", f"{_HR}/labor-contracts"),
    # 离职管理
    ("GET", f"{_HR}/departure-records"),
    ("POST", f"{_HR}/departure-ledger/query"),
    ("GET", f"{_HR}/offboarding-cases"),
    ("POST", f"{_HR}/departure-records"),
    # 证件资料库
    ("GET", f"{_HR}/certificates"),
    # 入职台账（含新员工入职培训页以前借用的年份选项接口）
    ("GET", f"{_HR}/onboarding-records"),
    ("GET", f"{_HR}/onboarding-records/filter-options"),
    ("GET", f"{_HR}/onboarding-records/export"),
    ("DELETE", f"{_HR}/onboarding-records/00000000-0000-0000-0000-000000000000"),
    # 工伤 / 纠纷台账
    ("GET", f"{_HR}/incidents"),
)


@pytest.mark.asyncio
async def test_training_role_cannot_read_or_write_personnel_management(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：只勾培训权限的角色，「人员管理」各页面的读接口和写接口一律 403——
    屏蔽是接口层面的，不靠菜单里看不见；知道地址直接调也拿不到员工档案、合同、离职、入职的数据。"""
    with _as_role(set(_TRAINING_ROLE)):
        for method, url in _PERSONNEL_PAGES:
            res = await client.request(method, url, json={})
            assert res.status_code == 403, f"{method} {url} → {res.status_code} {res.text[:200]}"


# ─── 三、打分类：权限门禁按「元组任一满足」放行，数据范围也得跟着用户实际持有的资源走 ───


@contextmanager
def _real_scope_by_resource(test_user: User, mapping: dict[str | None, str]) -> Iterator[None]:
    """让请求走真正的 get_hr_scope，数据范围按资源查 mapping（用完把覆盖赋回去）。

    模拟真实角色形态：哪类资源有权限就按哪类角色的范围算——培训管理员只有培训权限，
    培训资源算得出 department，档案资源算不出、落到 self_only。「档案 或 培训」这种
    元组权限横跨两个资源，范围要逐资源解析再合并取最宽，mapping 就是两个资源各自的答案。
    """
    default_scope = app.dependency_overrides[get_hr_scope]
    app.dependency_overrides.pop(get_hr_scope, None)

    async def _current_user(request: object, db: object = None, settings: object = None) -> User:
        return test_user

    async def _scope(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        return mapping.get(resource, mapping.get(None, "self_only"))

    try:
        with (
            patch("app.platform.identity.deps.get_current_user", new=_current_user),
            patch(
                "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
                new=_scope,
            ),
        ):
            yield
    finally:
        app.dependency_overrides[get_hr_scope] = default_scope


@pytest.mark.asyncio
async def test_training_role_can_tag_roster_person_in_scope(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：培训管理员凭培训管理权限过「员工标签」的门禁，能给自己部门、授权部门
    （可管理内容勾了员工档案、或全部内容）的名单人员打分类——本部门/授权部门内 200，
    范围外 403。

    业务背景：标签写接口的权限 = 档案管理 或 培训管理（任一满足），但数据范围此前只按
    第一个码的「档案」资源算——培训角色没有档案权限，范围被解析成「仅本人」，给任何人
    打分类都 403「仅可访问本人记录」，名单页提示「1 项分类保存失败，已还原」（2026-12-10
    陈丹兰在 QC 部给名单人员挂分类实测复现）。修复后范围按用户实际持有的资源（培训）解析，
    授权部门按 grant_scope 的员工档案内容参与。"""
    own, granted, other, grant_all = _rand("本部"), _rand("授权部"), _rand("范围外部"), _rand("全内容部")
    test_user.department = own
    _, person_own = await _add_person(db_session, department=own, hire_date=date(2024, 3, 1))
    _, person_granted = await _add_person(db_session, department=granted, hire_date=date(2024, 3, 1))
    _, person_all = await _add_person(db_session, department=grant_all, hire_date=date(2024, 3, 1))
    _, person_other = await _add_person(db_session, department=other, hire_date=date(2024, 3, 1))
    db_session.add_all([
        # 勾了员工档案内容的授权：标签这项功能生效
        HrUserDepartmentAccess(user_id=test_user.id, department=granted, scopes=["employee_profile"]),
        # 没选内容 = 全部内容：照常生效
        HrUserDepartmentAccess(user_id=test_user.id, department=grant_all, scopes=None),
    ])
    await db_session.flush()

    tag = _rand("培训分类")
    with _as_role({"hr:training:manage"}), _real_scope_by_resource(
        test_user, {"training": "department", "profile": "self_only"},
    ):
        for person in (person_own, person_granted, person_all):
            res = await client.post(f"{_HR}/employee-tags", json={
                "employee_number": person.employee_number, "tag_name": tag, "action": "add",
            })
            assert res.status_code == 200, f"{person.employee_number} → {res.text[:200]}"

        res = await client.post(f"{_HR}/employee-tags", json={
            "employee_number": person_other.employee_number, "tag_name": tag, "action": "add",
        })
        assert res.status_code == 403, res.text[:200]


@pytest.mark.asyncio
async def test_profile_role_keeps_tagging_own_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：只有档案权限的人打分类口径不变——范围仍按档案资源算，本部门照常能打、
    别的部门 403。元组合并取最宽后，培训资源解析不出（self_only）不会把档案权限用户的
    范围拉低，也不会借道培训资源越权。"""
    own, other = _rand("档案本部"), _rand("档案外部")
    test_user.department = own
    _, person_own = await _add_person(db_session, department=own, hire_date=date(2024, 3, 1))
    _, person_other = await _add_person(db_session, department=other, hire_date=date(2024, 3, 1))

    tag = _rand("档案分类")
    with _as_role({"hr:profile:update"}), _real_scope_by_resource(
        test_user, {"profile": "department", "training": "self_only"},
    ):
        res = await client.post(f"{_HR}/employee-tags", json={
            "employee_number": person_own.employee_number, "tag_name": tag, "action": "add",
        })
        assert res.status_code == 200, res.text[:200]

        res = await client.post(f"{_HR}/employee-tags", json={
            "employee_number": person_other.employee_number, "tag_name": tag, "action": "add",
        })
        assert res.status_code == 403, res.text[:200]


@pytest.mark.asyncio
async def test_grant_without_profile_content_does_not_unlock_tagging(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：授权部门勾了「可管理内容」但没勾员工档案时，名单照旧看得见（基础项），
    但给该部门人员打分类不生效——员工标签归「员工档案」内容，与部门数据权限的内容
    口径一致（培训人员名单恒生效 ≠ 人事功能全放开）。"""
    own, granted_no_profile = _rand("内容本部"), _rand("未勾档案部")
    test_user.department = own
    _, person = await _add_person(db_session, department=granted_no_profile, hire_date=date(2024, 3, 1))
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted_no_profile, scopes=["annual_plan"],
    ))
    await db_session.flush()

    with _as_role({"hr:training:manage"}), _real_scope_by_resource(
        test_user, {"training": "department", "profile": "self_only"},
    ):
        res = await client.post(f"{_HR}/employee-tags", json={
            "employee_number": person.employee_number, "tag_name": _rand("分类"), "action": "add",
        })
        assert res.status_code == 403, res.text[:200]

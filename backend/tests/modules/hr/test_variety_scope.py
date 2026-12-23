"""部门数据权限的「品种限定」（hr.user_department_access.varieties）。

一条授权可以在「可管理内容」之外再限定品种：这个部门里只能看到/选择/操作这些品种
关联的人员。口径（2026-12-11 用户拍板）：
- 匹配 = 名单「品种」∪「兼任品种」（顿号拆单项后取并集）；
- 限定的部门里只见匹配的人（2026-12-17 用户口径「只可见选中范围的人」，取代此前
  「没填品种的人恒可见」）：没填品种的人（两列都空或「——」）一并不可见；不在名单上的
  人（档案有、名单没有）同样没有品种信息，落在限定的部门里不可见，落在不受限的范围
  部门里照常可见；要放行个别人用授权上的「指定人员」；
- 品种只收窄「人」，部门级对象（年度计划、SOP 目录等）不收窄；
- 授权落在本人部门上同样生效（2026-12-16 用户口径）：「本部门只管某几个品种」靠这条授权配。

共享开发库有真实名单，人员全部用随机工号/随机部门名隔离，断言只围绕自己造的数据。
"""

from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import (
    HrAccessContext,
    _ensure_ledger_employee_in_scope,
    _resolve_scoped_departments,
)
from app.modules.hr.employee_sync.variety_scope import (
    person_varieties,
    person_visible,
    row_visible,
    visible_employee_numbers,
)
from app.modules.hr.grant_scopes import normalize_grant_varieties
from app.modules.hr.models import (
    Employee,
    HrUserDepartmentAccess,
    TrainingRosterProfile,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_roster_export import _table_rows
from tests.modules.hr.test_user_department_access_scopes import (
    _as_department_scoped_user,
)

_HR = "/api/v1/hr"
_ROSTER = f"{_HR}/employee-sync/training-roster"


# ─── 品种匹配规则（纯函数） ───


def test_person_varieties_splits_and_drops_placeholder() -> None:
    """品种集合：顿号拆单项、去空白去重；「——」是「没填品种」的写法，不算品种。"""
    assert person_varieties("达托一期", "万古、雷帕") == {"达托一期", "万古", "雷帕"}
    assert person_varieties("达托一期", "达托一期、 雷帕 ") == {"达托一期", "雷帕"}
    assert person_varieties("——", None) == set()
    assert person_varieties("", "  ") == set()


def test_row_visible_no_variety_hidden_in_restricted_department() -> None:
    """没填品种的人（两列都空或「——」）匹配不上任何限定品种：在限定的部门里不可见
    （2026-12-17 用户口径「只可见选中范围的人」），在不受限的范围部门里照常可见；
    体现部门限定、实际部门不受限时经实际部门可见。"""
    restrictions = {"提炼工程一部": frozenset({"达托一期"})}
    scoped = frozenset({"提炼工程一部", "提炼工程二部"})
    for variety, concurrent in ((None, None), ("——", None), ("", "——")):
        assert not row_visible(
            department="提炼工程一部", actual_department=None,
            variety=variety, concurrent_variety=concurrent,
            scoped_departments=scoped, restrictions=restrictions,
        )
    assert row_visible(
        department="提炼工程二部", actual_department=None,
        variety=None, concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
    )
    assert row_visible(
        department="提炼工程一部", actual_department="提炼工程二部",
        variety="——", concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
    )
    # 部门都不在范围里：与品种无关，不可见
    assert not row_visible(
        department="别的部门", actual_department=None,
        variety=None, concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
    )


def test_row_visible_matches_union_of_variety_and_concurrent() -> None:
    """有品种的人：品种或兼任品种任一命中限定即可见，都不命中不可见。"""
    restrictions = {"一部": frozenset({"达托一期"})}
    assert row_visible(
        department="一部", actual_department=None,
        variety="达托一期", concurrent_variety=None,
        scoped_departments=frozenset({"一部"}), restrictions=restrictions,
    )
    assert row_visible(
        department="一部", actual_department=None,
        variety="万古", concurrent_variety="米贝一期、达托一期",
        scoped_departments=frozenset({"一部"}), restrictions=restrictions,
    )
    assert not row_visible(
        department="一部", actual_department=None,
        variety="万古", concurrent_variety="雷帕",
        scoped_departments=frozenset({"一部"}), restrictions=restrictions,
    )


def test_row_visible_per_department_restrictions() -> None:
    """限定按部门区分：限定部门里不匹配的不可见，同时兼任不限部门的品种时经那个部门可见。"""
    restrictions = {"一部": frozenset({"达托一期"})}
    # 体现部门一部（限定、不匹配），实际部门二部（不限）→ 经实际部门可见
    assert row_visible(
        department="一部", actual_department="二部",
        variety="万古", concurrent_variety=None,
        scoped_departments=frozenset({"一部", "二部"}), restrictions=restrictions,
    )
    # 两个部门都限定于达托（此处只授了一部），只有一部且品种不符 → 不可见
    assert not row_visible(
        department="一部", actual_department=None,
        variety="万古", concurrent_variety=None,
        scoped_departments=frozenset({"一部", "二部"}), restrictions=restrictions,
    )


def test_row_visible_own_department_style_unrestricted_map() -> None:
    """restrictions 里没有的部门不受品种限定（映射缺失 = 不限定）。"""
    assert row_visible(
        department="一部", actual_department=None,
        variety="万古", concurrent_variety=None,
        scoped_departments=frozenset({"一部"}), restrictions={},
    )


def test_normalize_grant_varieties() -> None:
    """品种限定入参收敛：去空白、去重保序、空归 None；「——」（没填品种的行）保留，
    仅在名单页管理口径生效（2026-12-21 用户口径）。"""
    assert normalize_grant_varieties(["达托一期", " 达托一期 ", "万古"]) == ["达托一期", "万古"]
    assert normalize_grant_varieties(["——"]) == ["——"]
    assert normalize_grant_varieties(["达托一期", "——", "——"]) == ["达托一期", "——"]
    assert normalize_grant_varieties(["", "  "]) is None
    assert normalize_grant_varieties(None) is None
    assert normalize_grant_varieties([]) is None


def test_row_visible_dash_grant_matches_no_variety_rows_only_in_roster_mode() -> None:
    """限定里选了「——」：名单页管理口径（dash_matches_none=True）下没填品种的行可见；
    严格口径（缺省）下照旧不可见——SOP/厂级/花名册等场景的品种取人规则不变。"""
    restrictions = {"一部": frozenset({"达托一期", "——"})}
    scoped = frozenset({"一部"})
    for variety, concurrent in ((None, None), ("——", None), ("", "——")):
        assert not row_visible(
            department="一部", actual_department=None,
            variety=variety, concurrent_variety=concurrent,
            scoped_departments=scoped, restrictions=restrictions,
        )
        assert row_visible(
            department="一部", actual_department=None,
            variety=variety, concurrent_variety=concurrent,
            scoped_departments=scoped, restrictions=restrictions,
            dash_matches_none=True,
        )
    # 有品种但不命中的人，两种口径都不可见
    assert not row_visible(
        department="一部", actual_department=None,
        variety="万古", concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
        dash_matches_none=True,
    )
    # 命中品种的人照常可见
    assert row_visible(
        department="一部", actual_department=None,
        variety="达托一期", concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
        dash_matches_none=True,
    )


# ─── 解析：授权上的品种映射 ───


@pytest.mark.asyncio
async def test_resolve_returns_variety_map_including_own_department(
    db_session: AsyncSession, test_user: User,
) -> None:
    """授权的品种限定进映射，落在本人部门上同样生效；没填品种的授权不进映射。"""
    own, restricted, free = (_rand(n) for n in ("本部门", "限定部", "不限部"))
    db_session.add_all([
        HrUserDepartmentAccess(
            user_id=test_user.id, department=restricted, varieties=["达托一期", "莫昔"],
        ),
        HrUserDepartmentAccess(user_id=test_user.id, department=free),
        HrUserDepartmentAccess(user_id=test_user.id, department=own, varieties=["万古"]),
    ])
    await db_session.flush()

    departments, variety_map, _named = await _resolve_scoped_departments(db_session, test_user, own, None)
    assert departments == {own, restricted, free}
    assert variety_map == {
        restricted: frozenset({"达托一期", "莫昔"}), own: frozenset({"万古"}),
    }


@pytest.mark.asyncio
async def test_own_department_grant_applies_regardless_of_scopes(
    db_session: AsyncSession, test_user: User,
) -> None:
    """本人部门不受「可管理内容」约束：本人部门上的授权勾了内容，品种限定与指定人员在任何
    功能上都生效；别的部门上的同一条授权仍只管勾选的功能。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    db_session.add_all([
        HrUserDepartmentAccess(
            user_id=test_user.id, department=own, scopes=["annual_plan"],
            varieties=["万古"], employee_numbers=["1001"],
        ),
        HrUserDepartmentAccess(
            user_id=test_user.id, department=granted, scopes=["annual_plan"],
            varieties=["达托一期"], employee_numbers=["2001"],
        ),
    ])
    await db_session.flush()

    ledger_depts, ledger_map, ledger_named = await _resolve_scoped_departments(
        db_session, test_user, own, "training_ledger",
    )
    assert granted not in ledger_depts
    assert ledger_map == {own: frozenset({"万古"})}
    # 第三个返回值是指定人员按授权部门的归档（这里只看它跟着可管理内容走）
    assert ledger_named == {own: frozenset({"1001"})}

    plan_depts, plan_map, plan_named = await _resolve_scoped_departments(
        db_session, test_user, own, "annual_plan",
    )
    assert plan_depts == {own, granted}
    assert plan_map == {own: frozenset({"万古"}), granted: frozenset({"达托一期"})}
    assert plan_named == {own: frozenset({"1001"}), granted: frozenset({"2001"})}


@pytest.mark.asyncio
async def test_resolve_variety_only_when_scope_key_covered(
    db_session: AsyncSession, test_user: User,
) -> None:
    """品种限定跟着「可管理内容」走：授权只勾年度计划时，台账请求下这个部门连范围都不进。"""
    dept = _rand("限定部")
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=dept,
        scopes=["annual_plan"], varieties=["达托一期"],
    ))
    await db_session.flush()

    _depts, plan_map, _plan_named = await _resolve_scoped_departments(
        db_session, test_user, None, "annual_plan",
    )
    assert plan_map == {dept: frozenset({"达托一期"})}
    ledger_depts, ledger_map, _ledger_named = await _resolve_scoped_departments(
        db_session, test_user, None, "training_ledger",
    )
    assert dept not in ledger_depts and ledger_map == {}


@pytest.mark.asyncio
async def test_visible_employee_numbers_follows_rule(
    db_session: AsyncSession, test_user: User,
) -> None:
    """可见工号集：限定部门里只留品种匹配的人，品种不符与没填品种的都不留；
    有限定时返回 None（零开销快路径）。"""
    dept = _rand("限定部")
    numbers = {tag: f"RX{_rand()}" for tag in ("matched", "other", "none", "concurrent")}
    db_session.add_all([
        TrainingRosterProfile(
            employee_number=numbers["matched"], name="匹配", department=dept,
            variety="达托一期", position="操作工", status="在职",
        ),
        TrainingRosterProfile(
            employee_number=numbers["other"], name="不符", department=dept,
            variety="万古", position="操作工", status="在职",
        ),
        TrainingRosterProfile(
            employee_number=numbers["none"], name="没填", department=dept,
            variety="——", position="操作工", status="在职",
        ),
        TrainingRosterProfile(
            employee_number=numbers["concurrent"], name="兼任", department=dept,
            concurrent_variety="达托一期、万古", position="操作工", status="在职",
        ),
    ])
    await db_session.flush()

    restrictions = {dept: frozenset({"达托一期"})}
    visible = await visible_employee_numbers(
        db_session, frozenset({dept}), restrictions,
    )
    assert visible is not None
    assert visible == {numbers["matched"], numbers["concurrent"]}

    assert await visible_employee_numbers(db_session, frozenset({dept}), {}) is None


# ─── 授权接口：品种限定的增改 ───


@pytest.mark.asyncio
async def test_create_grant_with_varieties_round_trips(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """添加授权带品种限定：收敛后入库、列表原样带回；「——」保留（2026-12-21 用户口径：
    没填品种的行，仅名单页管理口径生效），品种选项随 meta 下发并含「——」。"""
    dept = _rand("授权部")
    db_session.add(TrainingRosterProfile(
        employee_number=f"RX{_rand()}", name="选项来源", department=dept,
        variety="达托一期", concurrent_variety="万古、雷帕",
        position="操作工", status="在职",
    ))
    await db_session.flush()

    res = await client.post("/api/v1/hr/user-department-access", json={
        "user_id": str(test_user.id), "department": dept,
        "varieties": ["达托一期", " 万古 ", "——", ""],
    })
    assert res.status_code == 201, res.text

    body = (await client.get("/api/v1/hr/user-department-access?page_size=200")).json()
    mine = [r for r in body["data"] if r["department"] == dept]
    assert len(mine) == 1
    # 去空白去重保序；「——」保留、空项丢弃
    assert mine[0]["varieties"] == ["达托一期", "万古", "——"]
    options = body["meta"]["grant_varieties"]
    assert {"达托一期", "万古", "雷帕", "——"} <= set(options)


@pytest.mark.asyncio
async def test_create_grant_without_varieties_means_unrestricted(
    client: AsyncClient, test_user: User,
) -> None:
    """不传或传空的品种限定都等于「不限定」，列表回空数组（存量授权行为不变）。"""
    payload_varieties: list[str] | None
    for payload_varieties in (None, []):
        dept = _rand("授权部")
        payload: dict[str, object] = {"user_id": str(test_user.id), "department": dept}
        if payload_varieties is not None:
            payload["varieties"] = payload_varieties
        res = await client.post("/api/v1/hr/user-department-access", json=payload)
        assert res.status_code == 201, res.text

        rows = (await client.get("/api/v1/hr/user-department-access?page_size=200")).json()["data"]
        mine = [r for r in rows if r["department"] == dept]
        assert mine[0]["varieties"] == []


@pytest.mark.asyncio
async def test_update_grant_scopes_and_varieties(client: AsyncClient, test_user: User) -> None:
    """已有授权可以同时改内容与品种：改成勾选、改回不限定都生效，列表同步。"""
    dept = _rand("授权部")
    await client.post("/api/v1/hr/user-department-access", json={
        "user_id": str(test_user.id), "department": dept, "varieties": ["达托一期"],
    })
    rows = (await client.get("/api/v1/hr/user-department-access?page_size=200")).json()["data"]
    grant_id = next(r["id"] for r in rows if r["department"] == dept)

    res = await client.put(f"/api/v1/hr/user-department-access/{grant_id}", json={
        "scopes": ["training_ledger"], "varieties": ["万古"],
    })
    assert res.status_code == 200, res.text
    assert res.json()["data"] == {
        "id": grant_id, "scopes": ["training_ledger"], "varieties": ["万古"],
        # 没指定人员的授权：工号与姓名都是空数组
        "employee_numbers": [], "people": [],
    }

    res = await client.put(f"/api/v1/hr/user-department-access/{grant_id}", json={"scopes": [], "varieties": []})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["varieties"] == []


# ─── 受限账号端到端：名单 / 档案 / 单人校验 / 名单编辑 ───


async def _add_roster_person(
    db_session: AsyncSession,
    *,
    name: str,
    department: str,
    actual_department: str | None = None,
    variety: str | None = None,
    concurrent_variety: str | None = None,
    with_archive: bool = False,
) -> str:
    """造一个名单行（可选带档案行），返回工号。随机工号隔离共享库的真实数据。"""
    number = f"RX{_rand()}"
    if with_archive:
        db_session.add(Employee(
            name=name, employee_number=number,
            department=actual_department or department,
            position="操作工", status="在职", hire_date=date(2020, 1, 1),
        ))
    db_session.add(TrainingRosterProfile(
        employee_number=number, name=name, department=department,
        actual_department=actual_department, variety=variety,
        concurrent_variety=concurrent_variety,
        position="操作工", status="在职", hire_date=date(2020, 1, 1),
    ))
    await db_session.flush()
    return number


@pytest.mark.asyncio
async def test_variety_restricted_user_sees_only_matching_people(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """品种限定的授权：名单与档案只见匹配品种的人，品种不符与没填品种的人都隐藏。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    matched = await _add_roster_person(
        db_session, name="达托甲", department=granted, variety="达托一期", with_archive=True,
    )
    other = await _add_roster_person(
        db_session, name="万古乙", department=granted, variety="万古", with_archive=True,
    )
    none_variety = await _add_roster_person(
        db_session, name="没填丙", department=granted, variety="——", with_archive=True,
    )
    concurrent = await _add_roster_person(
        db_session, name="兼任丁", department=granted, concurrent_variety="达托一期、万古",
        with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        numbers = {r["employee_number"] for r in roster}
        assert {matched, concurrent} <= numbers
        assert other not in numbers and none_variety not in numbers

        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        emp_numbers = {e["employee_number"] for e in employees}
        assert {matched, concurrent} <= emp_numbers
        assert other not in emp_numbers and none_variety not in emp_numbers


@pytest.mark.asyncio
async def test_variety_restricted_single_person_and_edit_guards(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """品种限定下的单人校验：不符品种的人详情 403、编辑名单 403；匹配的人照常。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    matched = await _add_roster_person(
        db_session, name="达托甲", department=granted, variety="达托一期", with_archive=True,
    )
    other = await _add_roster_person(
        db_session, name="万古乙", department=granted, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        assert (await client.get(f"{_HR}/employees/by-number/{other}")).status_code == 403
        assert (await client.get(f"{_HR}/employees/by-number/{matched}")).status_code == 200

        res = await client.put(f"{_ROSTER}/{other}", json={"duty": "测试职务"})
        assert res.status_code == 403, res.text
        res = await client.put(f"{_ROSTER}/{matched}", json={"duty": "测试职务"})
        assert res.status_code == 200, res.text


async def _add_roster_absent_employee(
    db_session: AsyncSession, *, name: str, department: str, position: str = "操作工",
) -> str:
    """造一个只在员工档案里、不在培训名单上的人（登记了合同期，劳动合同台账会出档案行），
    返回工号。随机工号隔离共享库的真实数据。"""
    number = f"RX{_rand()}"
    db_session.add(Employee(
        name=name, employee_number=number, department=department,
        position=position, status="在职", hire_date=date(2020, 1, 1),
        contract_start_date=date(2023, 1, 1),
        contract_end_date=date.today() + timedelta(days=30),
    ))
    await db_session.flush()
    return number


@pytest.mark.asyncio
async def test_roster_absent_archive_people_follow_their_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """档案里有、名单上没有的人没有品种信息：在带品种限定的授权部门里一并隐藏（档案列表
    不出、单人接口 403），在不受限的范围部门（这里是本人部门）里照常可见。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    in_granted = await _add_roster_absent_employee(
        db_session, name="限定部名单外", department=granted, position="限定部岗位",
    )
    in_own = await _add_roster_absent_employee(
        db_session, name="本部门名单外", department=own, position="本部门岗位",
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        emp_numbers = {e["employee_number"] for e in employees}
        assert in_own in emp_numbers and in_granted not in emp_numbers

        assert (await client.get(f"{_HR}/employees/by-number/{in_granted}")).status_code == 403
        assert (await client.get(f"{_HR}/employees/by-number/{in_own}")).status_code == 200

        # 筛选选项与列表同口径：限定部门的名单外的人不在，他的岗位进不了岗位选项
        options = (await client.get(f"{_HR}/employees/filter-options")).json()["data"]
        assert "限定部岗位" not in options["position"] and "本部门岗位" in options["position"]


@pytest.mark.asyncio
async def test_contract_ledger_narrows_roster_absent_people_of_restricted_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """在职劳动合同台账的「员工档案合同期」行：名单外的人在带品种限定的授权部门里不出，
    在不受限的本人部门里照出（台账的可见工号集与档案列表同一口径）。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    in_granted = await _add_roster_absent_employee(
        db_session, name="限定部名单外", department=granted,
    )
    in_own = await _add_roster_absent_employee(
        db_session, name="本部门名单外", department=own,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        res = await client.get(f"{_HR}/labor-contracts", params={"page_size": 100})
        assert res.status_code == 200, res.text
        numbers = {row["employee_number"] for row in res.json()["data"]}
        assert in_own in numbers and in_granted not in numbers


@pytest.mark.asyncio
async def test_contract_ledger_rows_follow_archive_department_for_roster_absent(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """电子合同行的名单外人员分支按「当前档案部门」判，不按合同行的部门快照（12-18 修复 +
    review 2nd-2 补 scoped 收口），列表与单人详情同口径：

    1. 签合同时在不受限部门、档案调进带品种限定的授权部门 → 列表隐藏、详情 403；
    2. 签合同时在受限部门、档案调出（还在范围内）→ 列表可见、详情 200；
    3. 合同部门在授权范围内、档案调到范围外的第三部门（不受限）→ 详情按 _archive_visible
       判 403（档案部门不在不受限的范围部门里）；列表只判「不在受限部门」会把这行留下，
       就出现「列表显示、点开 403」——两处必须同判「档案部门 ∈ scoped 且 ∉ restricted」。
    """
    from app.modules.hr.labor_contract.models import LaborContract

    own, granted, third = (_rand(n) for n in ("本部门", "限定部", "范围外"))
    # 1. 名单外：签合同时在「本部门」（不受限），档案现已调到「限定部」（受限）→ 隐藏
    moved_in = await _add_roster_absent_employee(
        db_session, name="调进受限部", department=granted,
    )
    # 2. 名单外：签合同时在「限定部」（受限），档案现已调到「本部门」（不受限）→ 可见
    moved_out = await _add_roster_absent_employee(
        db_session, name="调出受限部", department=own,
    )
    # 3. 名单外：合同部门在授权范围内，档案调到范围外的第三部门（没配品种限定）→ 两边都不可见
    moved_away = await _add_roster_absent_employee(
        db_session, name="调出范围", department=third,
    )
    for number, name, department in (
        (moved_in, "调进受限部", own), (moved_out, "调出受限部", granted),
        (moved_away, "调出范围", granted),
    ):
        db_session.add(LaborContract(
            employee_number=number, name=name, department=department,
            seq_no=1, term_type=LaborContract.TERM_FIXED_3Y,
            start_date=date(2024, 1, 1), end_date=date.today() + timedelta(days=300),
        ))
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        res = await client.get(f"{_HR}/labor-contracts", params={"page_size": 100})
        assert res.status_code == 200, res.text
        numbers = {row["employee_number"] for row in res.json()["data"]}
        assert moved_in not in numbers, "档案已调进受限部门：合同行应隐藏（详情也 403）"
        assert moved_away not in numbers, (
            "档案已调出数据范围：合同行应隐藏——只判「不在受限部门」会把它留下，点开详情却 403"
        )
        assert moved_out in numbers, "档案已调出受限部门：合同行应可见（详情也放行）"

        # 与单人详情同口径（review 2nd-2：真正请求详情接口，不是重复查列表）：
        # 列表隐藏的两个点开 403，可见的那个 200
        contracts = {r["employee_number"]: r for r in res.json()["data"]}
        detail_visible = await client.get(
            f"{_HR}/labor-contracts/{contracts[moved_out]['id']}"
        )
        assert detail_visible.status_code == 200, detail_visible.text
        for number in (moved_in, moved_away):
            contract_id = await db_session.scalar(
                select(LaborContract.id).where(LaborContract.employee_number == number)
            )
            detail_hidden = await client.get(f"{_HR}/labor-contracts/{contract_id}")
            assert detail_hidden.status_code == 403, (
                f"{number} 的详情应 403（档案部门不在不受限的范围部门里）"
            )


@pytest.mark.asyncio
async def test_grant_without_varieties_keeps_old_behaviour(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """回归：没选品种限定的授权（存量形态）下，部门里所有人都照常可见。"""
    own, granted = (_rand(n) for n in ("本部门", "授权部"))
    other = await _add_roster_person(
        db_session, name="万古乙", department=granted, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(user_id=test_user.id, department=granted))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        assert other in {r["employee_number"] for r in roster}
        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        assert other in {e["employee_number"] for e in employees}


@pytest.mark.asyncio
async def test_variety_limit_on_own_department_narrows_roster_and_export(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """授权落在本人部门上（2026-12-16 用户口径「同样生效」）：培训管理员在自己部门里只见
    所选品种关联的人——名单、花名册导出都收窄到匹配品种（没填品种的人也不出），不符品种的
    人改名单 403。以前本人部门恒不限定，设置页填了品种限定却导出整个部门。"""
    own = _rand("本部门")
    matched = await _add_roster_person(
        db_session, name="万古甲", department=own, variety="万古", with_archive=True,
    )
    other = await _add_roster_person(
        db_session, name="达托乙", department=own, variety="达托一期", with_archive=True,
    )
    none_variety = await _add_roster_person(
        db_session, name="没填丙", department=own, variety="——", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=own, varieties=["万古"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        numbers = {r["employee_number"] for r in roster}
        assert matched in numbers
        assert other not in numbers and none_variety not in numbers

        # 花名册：选部门与不选部门（数据范围只有一个部门时自动落到它）都按品种收窄
        for params in ({}, {"department": own}):
            res = await client.get(f"{_HR}/roster", params=params)
            assert res.status_code == 200, res.text
            text = "\n".join(cell for row in _table_rows(res.content) for cell in row)
            assert "万古甲" in text
            assert "达托乙" not in text and "没填丙" not in text

        res = await client.put(f"{_ROSTER}/{other}", json={"duty": "测试职务"})
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_ledger_guard_rejects_hidden_variety_person(
    db_session: AsyncSession, test_user: User,
) -> None:
    """台账写入守卫：品种限定下，品种不符与没填品种的人都 403；匹配的人放行；不在名单上的
    人按守卫既有口径拒绝（无法确认记录归属，与品种无关）。"""
    dept = _rand("限定部")
    matched = await _add_roster_person(
        db_session, name="达托甲", department=dept, variety="达托一期",
    )
    other = await _add_roster_person(
        db_session, name="万古乙", department=dept, variety="万古",
    )
    none_variety = await _add_roster_person(
        db_session, name="没填丙", department=dept, variety="——",
    )
    scope = HrAccessContext(
        user=test_user, data_scope="department", department=None,
        employee_number=test_user.employee_no,
        scoped_departments=frozenset({dept}),
        scoped_varieties={dept: frozenset({"达托一期"})},
    )
    await _ensure_ledger_employee_in_scope(db_session, scope, matched)
    from app.core.exceptions import ForbiddenException

    with pytest.raises(ForbiddenException):
        await _ensure_ledger_employee_in_scope(db_session, scope, other)
    with pytest.raises(ForbiddenException):
        await _ensure_ledger_employee_in_scope(db_session, scope, none_variety)
    with pytest.raises(ForbiddenException):
        await _ensure_ledger_employee_in_scope(db_session, scope, f"RX{_rand()}")


@pytest.mark.asyncio
async def test_person_visible_on_detached_scope(
    db_session: AsyncSession, test_user: User,
) -> None:
    """行级单人判定：手工构造的上下文（无预计算可见集）也能按规则放行/拦下——名单上的人按
    品种判（没填品种的拦下）；名单上没有的人按档案部门判：范围部门全带限定时不放行，
    档案落在不受限的范围部门里才放行。"""
    dept, free = (_rand(n) for n in ("限定部", "不限部"))
    matched = await _add_roster_person(
        db_session, name="达托甲", department=dept, variety="达托一期",
    )
    other = await _add_roster_person(
        db_session, name="万古乙", department=dept, variety="万古",
    )
    none_variety = await _add_roster_person(
        db_session, name="没填丙", department=dept, variety="——",
    )
    archive_in_restricted = await _add_roster_absent_employee(
        db_session, name="限定部名单外", department=dept,
    )
    archive_in_free = await _add_roster_absent_employee(
        db_session, name="不限部名单外", department=free,
    )
    restrictions = {dept: frozenset({"达托一期"})}

    assert await person_visible(db_session, matched, frozenset({dept}), restrictions)
    assert not await person_visible(db_session, other, frozenset({dept}), restrictions)
    assert not await person_visible(db_session, none_variety, frozenset({dept}), restrictions)
    # 范围里只有限定的部门：名单外的人（以及哪儿都查不到的工号）都不放行
    assert not await person_visible(
        db_session, archive_in_restricted, frozenset({dept}), restrictions,
    )
    assert not await person_visible(db_session, f"RX{_rand()}", frozenset({dept}), restrictions)
    # 范围里还有不受限的部门：档案在那个部门里的才放行
    both = frozenset({dept, free})
    assert not await person_visible(db_session, archive_in_restricted, both, restrictions)
    assert await person_visible(db_session, archive_in_free, both, restrictions)


@pytest.mark.asyncio
async def test_dash_grant_shows_no_variety_people_only_in_roster_page(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """「——」限定（2026-12-21 用户口径）：已归位但没填品种的人只在名单页可见/可编辑；
    体现部门未分类的人不受品种限定（2026-12-22 口径），名单页与员工档案等严格场景都照常可见。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    uncategorized = await _add_roster_person(
        db_session, name="未归类丁", department="未分类",
        actual_department=granted, variety="——", with_archive=True,
    )
    none_variety = await _add_roster_person(
        db_session, name="没填丙", department=granted, variety=None, with_archive=True,
    )
    other = await _add_roster_person(
        db_session, name="万古乙", department=granted, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期", "——"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        # 严格口径（其他页面同款，不传 include_no_variety）：未分类的人豁免可见；
        # 已归位但没填品种的人不可见
        strict = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        strict_numbers = {r["employee_number"] for r in strict}
        assert uncategorized in strict_numbers
        assert none_variety not in strict_numbers

        # 名单页（管理口径，传 include_no_variety=true）：没填品种的人也可见，
        # 未分类页签列实际部门命中的未归类人
        roster = (await client.get(f"{_ROSTER}?page_size=200&include_no_variety=true")).json()["data"]
        numbers = {r["employee_number"] for r in roster}
        assert {uncategorized, none_variety} <= numbers
        assert other not in numbers

        tab = (await client.get(
            f"{_ROSTER}?page_size=200&department=未分类&include_no_variety=true",
        )).json()["data"]
        tab_numbers = {r["employee_number"] for r in tab}
        assert uncategorized in tab_numbers
        assert none_variety not in tab_numbers and other not in tab_numbers

        # 员工档案（与 SOP/厂级/花名册同一严格口径）：未分类的人豁免可见，
        # 已归位但没填品种的人仍隐藏
        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        emp_numbers = {e["employee_number"] for e in employees}
        assert uncategorized in emp_numbers
        assert none_variety not in emp_numbers

        # 导出与列表同一份可见集（第 4 条评审）：带参数时没填品种的人进 Excel，
        # 行数与列表一致；不带参数时未分类的人照进（豁免）、没填品种的不进
        from io import BytesIO

        from openpyxl import load_workbook

        exp = await client.get(
            f"{_ROSTER}/export", params={"include_no_variety": "true"},
        )
        assert exp.status_code == 200, exp.text
        ws = load_workbook(BytesIO(exp.content)).worksheets[0]
        exported = {row[0] for row in ws.iter_rows(min_row=2, values_only=True) if row[0]}
        assert {uncategorized, none_variety} <= exported
        exp_strict = await client.get(f"{_ROSTER}/export")
        ws_strict = load_workbook(BytesIO(exp_strict.content)).worksheets[0]
        exported_strict = {
            row[0] for row in ws_strict.iter_rows(min_row=2, values_only=True) if row[0]
        }
        assert uncategorized in exported_strict
        assert none_variety not in exported_strict

        # 名单页编辑放行：把没品种的人改成有品种（这正是管理口径的目的）
        res = await client.put(f"{_ROSTER}/{uncategorized}", json={"variety": "达托一期"})
        assert res.status_code == 200, res.text


def test_row_visible_uncategorized_department_exempt_from_variety() -> None:
    """体现部门未归位（未分类）的人不受品种限定（2026-12-22 用户口径「当他有
    体现部门的时候品种才生效」）：品种不符、没填品种都照常可见；归位成真实
    部门后照旧按品种判；实际部门是未分类（档案空部门兜底）但体现部门真实的，
    品种照常生效——豁免只看体现部门。"""
    restrictions = {"一部": frozenset({"达托一期"})}
    scoped = frozenset({"一部"})
    for variety, concurrent in (("万古", None), (None, None), ("——", "——")):
        # 体现部门未分类、实际部门命中受限部门：豁免，品种对不对都可见
        assert row_visible(
            department="未分类", actual_department="一部",
            variety=variety, concurrent_variety=concurrent,
            scoped_departments=scoped, restrictions=restrictions,
        )
        # 体现部门空（还没归位的另一种形态）同样豁免
        assert row_visible(
            department=None, actual_department="一部",
            variety=variety, concurrent_variety=concurrent,
            scoped_departments=scoped, restrictions=restrictions,
        )
    # 归位成真实部门：品种不符照旧不可见（口径只豁免未归位的人）
    assert not row_visible(
        department="一部", actual_department="未分类",
        variety="万古", concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
    )
    # 体现部门与实际部门都不在范围里：与豁免无关，照旧不可见
    assert not row_visible(
        department="未分类", actual_department="别的部门",
        variety=None, concurrent_variety=None,
        scoped_departments=scoped, restrictions=restrictions,
    )


@pytest.mark.asyncio
async def test_uncategorized_people_exempt_from_variety_limit(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """端到端复现「代理培训管理员看未分类页签没人」的口径修复：授权品种限定不含
    「——」时，体现部门未分类的人（实际部门在授权范围）也照常可见——名单页、未分类
    页签、员工档案、单人详情都放行，管理员先把人归位；归位成真实部门后同一个人
    立刻按品种收窄（这就是「有体现部门时品种才生效」）。"""
    own, granted = (_rand(n) for n in ("本部门", "限定部"))
    uncat_mismatch = await _add_roster_person(
        db_session, name="未归类甲", department="未分类",
        actual_department=granted, variety="达托一期", with_archive=True,
    )
    uncat_none = await _add_roster_person(
        db_session, name="未归类乙", department="未分类",
        actual_department=granted, variety=None, with_archive=True,
    )
    classified_none = await _add_roster_person(
        db_session, name="已归位没填丙", department=granted, variety=None, with_archive=True,
    )
    classified_match = await _add_roster_person(
        db_session, name="万古丁", department=granted, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["万古"],
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        # 名单页（不含「——」的严格限定）：未分类的人豁免可见；已归位没填品种的不可见
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        numbers = {r["employee_number"] for r in roster}
        assert {uncat_mismatch, uncat_none, classified_match} <= numbers
        assert classified_none not in numbers

        # 「未分类」页签：未归位的人都在（这就是之前「没人」的修复点）
        tab = (await client.get(f"{_ROSTER}?page_size=200&department=未分类")).json()["data"]
        tab_numbers = {r["employee_number"] for r in tab}
        assert {uncat_mismatch, uncat_none} <= tab_numbers
        assert classified_none not in tab_numbers and classified_match not in tab_numbers

        # 员工档案与单人详情同口径：豁免放行、已归位没品种的拦下
        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        emp_numbers = {e["employee_number"] for e in employees}
        assert uncat_mismatch in emp_numbers and uncat_none in emp_numbers
        assert classified_none not in emp_numbers
        assert (await client.get(f"{_HR}/employees/by-number/{uncat_mismatch}")).status_code == 200
        assert (await client.get(f"{_HR}/employees/by-number/{classified_none}")).status_code == 403

        # 归位：把未归类甲的体现部门改成真实部门（豁免放行这次编辑）
        res = await client.put(
            f"{_ROSTER}/{uncat_mismatch}", json={"department": granted},
        )
        assert res.status_code == 200, res.text
        # 归位后品种立即生效：达托对不上万古，名单页与未分类页签都不再出现他
        roster_after = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        after_numbers = {r["employee_number"] for r in roster_after}
        assert uncat_mismatch not in after_numbers
        assert uncat_none in after_numbers and classified_match in after_numbers
        tab_after = (await client.get(f"{_ROSTER}?page_size=200&department=未分类")).json()["data"]
        assert uncat_mismatch not in {r["employee_number"] for r in tab_after}


@pytest.mark.asyncio
async def test_restricted_admin_cannot_write_variety_dict(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """品种字典是全局数据（2026-12-21 评审口径）：数据范围受限的培训管理员
    即使有培训管理权限，新增/改名/停用/删除也一律 403。"""
    own = _rand("本部门")
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        res = await client.post("/api/v1/hr/training-varieties", json={"name": "新品种"})
        assert res.status_code == 403, res.text
        res = await client.get("/api/v1/hr/training-varieties")
        assert res.status_code == 200, res.text  # 列表可看


def test_preserve_invisible_rows_keeps_only_invisible() -> None:
    """保存合并口径：只保留「对编辑器不可见」的存量行，可见/已提交/失效池外的不留。"""
    from app.modules.hr.employee_sync.variety_scope import (
        mask_person_rows,
        preserve_invisible_rows,
    )

    existing = [
        {"employee_number": "1", "name": "可见"},
        {"employee_number": "2", "name": "对方"},
        {"employee_number": "3", "name": "离职"},
    ]
    # 有部门池校验：只保留仍在池里的不可见人
    assert preserve_invisible_rows(
        existing, new_numbers={"1"}, visible=frozenset({"1"}),
        valid_numbers=frozenset({"2"}),
    ) == [{"employee_number": "2", "name": "对方"}]
    # 无池校验（跨部门补充/移出名单）：不可见的一律保留
    assert preserve_invisible_rows(
        existing, {"1"}, frozenset({"1"}), valid_numbers=None,
    ) == [
        {"employee_number": "2", "name": "对方"},
        {"employee_number": "3", "name": "离职"},
    ]
    # 没有品种限定：不保留任何东西（原快照就是全量的，由新名单整体替换）
    assert preserve_invisible_rows(existing, {"1"}, None) == []
    # 本次提交已包含的工号不算「被覆盖」
    assert preserve_invisible_rows(
        existing, {"2"}, frozenset({"1"}), valid_numbers=frozenset({"2"}),
    ) == []
    # 屏蔽不改变原行
    assert mask_person_rows(existing, frozenset({"1"})) == [
        {"employee_number": "1", "name": "可见"},
    ]


@pytest.mark.asyncio
async def test_session_visible_variety_rule() -> None:
    """场次级品种屏蔽的判定规则（2026-12-22 口径「连场次也互相看不见」）：

    场次按人员快照归品种——trainees ∪ manual_personnel 的工号集与可见集有交集即可见；
    没排人的空壳场次对所有人可见；没有品种限定（visible=None）恒可见。
    业务上：同部门两个品种管理员各自登记的场次互相看不见，谁也覆盖不了谁。
    """
    from app.modules.hr.employee_sync.variety_scope import session_visible

    mine = [{"employee_number": "V001", "name": "我方人"}]
    theirs = [{"employee_number": "O001", "name": "对方人"}]
    visible = frozenset({"V001"})

    # 没有品种限定：一切照常（HR 全量账号零变化）
    assert session_visible(trainees=theirs, manual_personnel=None, visible=None) is True
    # 名单里有一个自己可见的人 → 场次可见
    assert session_visible(trainees=mine, manual_personnel=None, visible=visible) is True
    # trainees 全是对方、manual 里也没有自己 → 整场不可见
    assert session_visible(trainees=theirs, manual_personnel=None, visible=visible) is False
    # 快照主体是对方的、单独点选里有自己 → 可见（manual_personnel 同样参与归属判定）
    assert session_visible(trainees=theirs, manual_personnel=mine, visible=visible) is True
    # 空壳场次（两份快照都没人）：对所有人可见——谁先排上人就归谁的品种
    assert session_visible(trainees=None, manual_personnel=None, visible=visible) is True
    assert session_visible(trainees=[], manual_personnel=[], visible=visible) is True
    # 行不是 dict 的按空跳过（脏数据不炸判定）
    assert session_visible(trainees=["bad"], manual_personnel=None, visible=visible) is True
    # 混品种场次（自己的人也在里面）：对每个涉及的品种都可见
    assert session_visible(trainees=[*mine, *theirs], manual_personnel=None, visible=visible) is True

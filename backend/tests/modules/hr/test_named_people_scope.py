"""部门数据权限的「指定人员」（hr.user_department_access.employee_numbers）。

一条授权除了品种限定，还可以指定人员：这些人在本授权下恒可见——不受品种限定、也不受
部门限制。口径（2026-12-15 用户拍板）是「额外放行、可跨部门」：授权原来能看的人不变，
指定的人加在上面；同一个人对同一个部门只有一条授权，所以只有这种口径能让管理员同时看
「本品种的人 + 几个兼任的人」。范围只有培训管理（2026-12-16 用户口径：人事的不涉及）。

2026-12-16 用户补充：指定的意思是「这位管理员能管理这几个人」——不分部门的取人里恒可见，
按部门取人时算这条授权部门的成员（B 部门的管理员要能给兼任过来的张三做 B 部门的材料：
部门页签、按部门导出、SOP / 厂级的部门人员、评估表人数、成绩反查工号都带上他），
部门一栏照实写他自己的体现部门。

动机是名单上的兼任人员：一个人在名单上只有一行，兼任部门只记在行上、不参与数据范围判定，
体现部门和实际部门都不在授权部门里的兼任人员，部门规则带不进来。

共享开发库有真实名单，人员全部用随机工号/随机部门名隔离，断言只围绕自己造的数据。
"""

from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import (
    HrAccessContext,
    _all_named_people,
    _ensure_ledger_employee_in_scope,
    _resolve_scoped_departments,
    _resolve_visible_numbers,
)
from app.modules.hr.employee_sync.service import EmployeeSyncService
from app.modules.hr.grant_scopes import normalize_grant_employee_numbers
from app.modules.hr.models import (
    Employee,
    HrUserDepartmentAccess,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.service.factory_training import _department_all_trainees
from app.modules.hr.service.sop_training import (
    _department_all_personnel,
    _record_trainees,
)
from app.modules.hr.service.training_attendees import (
    SICK_WORK_STATUS,
    name_lookup_scope,
    query_leave_counts,
)
from app.modules.hr.service.training_person import (
    TrainingPerson,
    ensure_training_person_in_scope,
    roster_scope_condition,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_user_department_access_scopes import (
    _as_department_scoped_user,
    _first_matched_permission,
)

_HR = "/api/v1/hr"
_GRANTS = f"{_HR}/user-department-access"
_ROSTER = f"{_HR}/employee-sync/training-roster"


# ─── 造数据 ───


async def _add_person(
    db_session: AsyncSession,
    *,
    name: str,
    department: str,
    actual_department: str | None = None,
    variety: str | None = None,
    with_archive: bool = False,
    status: str = "在职",
) -> str:
    """造一个名单行（可选带档案行），返回工号。随机工号隔离共享库的真实数据。"""
    number = f"RX{_rand()}"
    if with_archive:
        db_session.add(Employee(
            name=name, employee_number=number, department=department,
            position="操作工", status="在职", hire_date=date(2020, 1, 1),
        ))
    db_session.add(TrainingRosterProfile(
        employee_number=number, name=name, department=department,
        actual_department=actual_department, variety=variety,
        position="操作工", status=status, hire_date=date(2020, 1, 1),
    ))
    await db_session.flush()
    return number


def _person(number: str, department: str) -> TrainingPerson:
    """按名单行造一个取数用的 TrainingPerson（培训文档按人取数的口径）。"""
    return TrainingPerson(
        employee_number=number, name="测试", department=department, position="操作工",
        job_category=None, status="在职", hire_date=None, education=None,
        graduation_date=None,
    )


async def _restricted_scope(
    db_session: AsyncSession, test_user: User, own: str, scope_key: str | None = None,
) -> HrAccessContext:
    """按 deps 的真实解析步骤组一个部门范围的上下文（授权、品种、指定人员都从库里解析）。"""
    departments, varieties, named_by_department = await _resolve_scoped_departments(
        db_session, test_user, own, scope_key,
    )
    named = _all_named_people(named_by_department)
    return HrAccessContext(
        user=test_user, data_scope="department", department=own,
        employee_number=test_user.employee_no,
        scoped_departments=departments, scoped_varieties=varieties,
        visible_employee_numbers=await _resolve_visible_numbers(
            db_session, departments, varieties, named,
        ),
        named_employee_numbers=named,
        named_by_department=named_by_department,
    )


# ─── 入参收敛与解析 ───


def test_normalize_grant_employee_numbers() -> None:
    """指定人员入参收敛：去空白、去重保序、空归 None；全空白也算没有指定人员。"""
    assert normalize_grant_employee_numbers(["1001", " 1002 ", "1001"]) == ["1001", "1002"]
    assert normalize_grant_employee_numbers(["", "  "]) is None
    assert normalize_grant_employee_numbers(None) is None
    assert normalize_grant_employee_numbers([]) is None


@pytest.mark.asyncio
async def test_resolve_collects_named_people_and_follows_scope_key(
    db_session: AsyncSession, test_user: User,
) -> None:
    """解析授权时把指定人员按授权部门归档（授权部门 → 工号集，指定的人算这个部门的成员）：
    跟着「可管理内容」走（授权只勾年度计划时，台账请求下不算），本人部门上的授权也照常算
    （它只放行不收窄，不像品种限定要对本部门豁免）。"""
    own, ledger_dept, plan_dept = (_rand(n) for n in ("本部门", "台账部", "计划部"))
    db_session.add_all([
        HrUserDepartmentAccess(
            user_id=test_user.id, department=ledger_dept, employee_numbers=["1001", "1002"],
        ),
        HrUserDepartmentAccess(
            user_id=test_user.id, department=plan_dept, scopes=["annual_plan"],
            employee_numbers=["2001"],
        ),
        HrUserDepartmentAccess(user_id=test_user.id, department=own, employee_numbers=["3001"]),
    ])
    await db_session.flush()

    _depts, _varieties, named = await _resolve_scoped_departments(
        db_session, test_user, own, "training_ledger",
    )
    assert named == {ledger_dept: frozenset({"1001", "1002"}), own: frozenset({"3001"})}
    # 不分部门的取人用的是并出来的全集
    assert _all_named_people(named) == {"1001", "1002", "3001"}

    _depts, _varieties, plan_named = await _resolve_scoped_departments(
        db_session, test_user, own, "annual_plan",
    )
    assert plan_named == {
        ledger_dept: frozenset({"1001", "1002"}), plan_dept: frozenset({"2001"}),
        own: frozenset({"3001"}),
    }


@pytest.mark.asyncio
async def test_visible_set_unions_named_people_under_variety_limit(
    db_session: AsyncSession, test_user: User,
) -> None:
    """授权同时有品种限定和指定人员：可见工号集要把指定的人并进来，否则他们会被品种规则挡住；
    只有指定人员、没有品种限定时仍返回 None（走部门条件上的放行，不触发可见集过滤）。"""
    granted, outside = (_rand(n) for n in ("授权部", "兼任部"))
    matched = await _add_person(
        db_session, name="达托甲", department=granted, variety="达托一期",
    )
    hidden = await _add_person(db_session, name="万古乙", department=granted, variety="万古")
    named = await _add_person(db_session, name="兼任丙", department=outside, variety="万古")

    restrictions = {granted: frozenset({"达托一期"})}
    visible = await _resolve_visible_numbers(
        db_session, frozenset({granted, outside}), restrictions, frozenset({named}),
    )
    assert visible is not None
    assert visible == {matched, named}
    assert hidden not in visible

    assert await _resolve_visible_numbers(
        db_session, frozenset({granted, outside}), {}, frozenset({named}),
    ) is None


# ─── 上下文上的放行入口 ───


def test_named_condition_and_is_named_person(test_user: User) -> None:
    """指定人员条件：没有指定人员返回 None（调用方不必再 OR），有时是「工号 IN 指定人员」；
    is_named_person 空工号恒为 False。"""
    empty = HrAccessContext(
        user=test_user, data_scope="department", department=None, employee_number=None,
    )
    assert empty.named_person_condition(TrainingRosterProfile.employee_number) is None
    assert not empty.is_named_person("1001")

    scoped = HrAccessContext(
        user=test_user, data_scope="department", department=None, employee_number=None,
        named_employee_numbers=frozenset({"1001", "1002"}),
    )
    cond = scoped.named_person_condition(TrainingRosterProfile.employee_number)
    assert cond is not None
    compiled = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "training_roster_profiles.employee_number IN" in compiled
    assert "1001" in compiled and "1002" in compiled
    assert scoped.is_named_person("1001")
    assert not scoped.is_named_person("1003")
    assert not scoped.is_named_person(None)


@pytest.mark.asyncio
async def test_roster_scope_condition_ors_named_people(test_user: User) -> None:
    """名单查询的范围条件 = 部门命中 OR 指定人员，再 AND 可见工号集（品种限定）。"""
    scoped = HrAccessContext(
        user=test_user, data_scope="department", department="本部", employee_number=None,
        scoped_departments=frozenset({"授权部"}),
        named_employee_numbers=frozenset({"1001"}),
        visible_employee_numbers=frozenset({"1001", "9001"}),
    )
    cond = roster_scope_condition(scoped)
    assert cond is not None
    compiled = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "training_roster_profiles.department IN" in compiled
    assert "training_roster_profiles.employee_number IN" in compiled
    # 部门条件与指定人员先 OR，整体再与可见工号集 AND
    assert compiled.index(" OR ") < compiled.index(" AND ")


@pytest.mark.asyncio
async def test_guards_pass_named_person_from_other_department(
    db_session: AsyncSession, test_user: User,
) -> None:
    """四个单人守卫对指定人员放行（他们的部门在授权部门之外、品种也对不上限定）；
    没被指定的同部门的人照旧被拦。"""
    own, granted, outside = (_rand(n) for n in ("本部门", "授权部", "兼任部"))
    named = await _add_person(db_session, name="兼任丙", department=outside, variety="万古")
    other = await _add_person(
        db_session, name="兼任丁", department=outside, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
        employee_numbers=[named],
    ))
    await db_session.flush()
    scope = await _restricted_scope(db_session, test_user, own)
    assert scope.named_employee_numbers == {named}

    # 员工档案守卫 + 品种守卫
    emp = (await db_session.execute(
        select(Employee).where(Employee.employee_number == other)
    )).scalar_one()
    with pytest.raises(ForbiddenException):
        scope.ensure_can_access_employee(emp)
    with pytest.raises(ForbiddenException):
        await scope.ensure_person_visible(db_session, other)
    named_emp = Employee(
        name="兼任丙", employee_number=named, department=outside, position="操作工",
    )
    scope.ensure_can_access_employee(named_emp)
    await scope.ensure_person_visible(db_session, named)

    # 培训台账写入守卫
    await _ensure_ledger_employee_in_scope(db_session, scope, named)
    with pytest.raises(ForbiddenException):
        await _ensure_ledger_employee_in_scope(db_session, scope, other)

    # 培训文档按人取数的守卫
    ensure_training_person_in_scope(scope, _person(named, outside))
    with pytest.raises(ForbiddenException):
        ensure_training_person_in_scope(scope, _person(other, outside))


# ─── 授权接口 ───


@pytest.mark.asyncio
async def test_create_grant_with_people_round_trips_and_resolves_names(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """添加授权带指定人员：收敛后入库，列表把工号带成姓名和体现部门；不传的授权回空数组。"""
    granted, outside = (_rand(n) for n in ("授权部", "兼任部"))
    named = await _add_person(db_session, name="兼任丙", department=outside)
    await db_session.flush()

    res = await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": granted,
        "employee_numbers": [named, f" {named} ", named],
    })
    assert res.status_code == 201, res.text

    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    mine = next(r for r in rows if r["department"] == granted)
    # 去空白去重保序
    assert mine["employee_numbers"] == [named]
    assert mine["people"] == [{"employee_number": named, "name": "兼任丙", "department": outside}]

    other = _rand("没指定")
    assert (await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": other,
    })).status_code == 201
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    plain = next(r for r in rows if r["department"] == other)
    assert plain["employee_numbers"] == [] and plain["people"] == []


@pytest.mark.asyncio
async def test_grant_rejects_numbers_not_on_roster(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """指定了名单上没有的工号：添加和修改都 400 并报出是哪个工号——静默收下会让人以为已经放行。"""
    granted = _rand("授权部")
    known = await _add_person(db_session, name="名单上", department=granted)
    unknown = f"RX{_rand()}"
    res = await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": granted, "employee_numbers": [known, unknown],
    })
    assert res.status_code == 400, res.text
    assert unknown in res.json()["message"] and known not in res.json()["message"]

    assert (await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": granted, "employee_numbers": [known],
    })).status_code == 201
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    grant_id = next(r["id"] for r in rows if r["department"] == granted)
    res = await client.put(f"{_GRANTS}/{grant_id}", json={"employee_numbers": [unknown]})
    assert res.status_code == 400, res.text
    # 被拒的修改不落库
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    assert next(r for r in rows if r["department"] == granted)["employee_numbers"] == [known]


@pytest.mark.asyncio
async def test_update_grant_changes_and_clears_people(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """修改授权可以换人、清空指定人员；接口返回工号与解析好的姓名，列表同步。"""
    granted = _rand("授权部")
    first = await _add_person(db_session, name="甲", department=granted)
    second = await _add_person(db_session, name="乙", department=granted)
    await client.post(_GRANTS, json={
        "user_id": str(test_user.id), "department": granted, "employee_numbers": [first],
    })
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    grant_id = next(r["id"] for r in rows if r["department"] == granted)

    res = await client.put(f"{_GRANTS}/{grant_id}", json={
        "scopes": ["training_ledger"], "varieties": ["万古"], "employee_numbers": [second],
    })
    assert res.status_code == 200, res.text
    assert res.json()["data"] == {
        "id": grant_id, "scopes": ["training_ledger"], "varieties": ["万古"],
        "employee_numbers": [second],
        "people": [{"employee_number": second, "name": "乙", "department": granted}],
    }
    rows = (await client.get(f"{_GRANTS}?page_size=200")).json()["data"]
    assert next(r for r in rows if r["department"] == granted)["employee_numbers"] == [second]

    # 都传空 = 全部内容 + 不限定 + 没有指定人员
    res = await client.put(f"{_GRANTS}/{grant_id}", json={"scopes": [], "varieties": []})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["employee_numbers"] == []
    assert res.json()["data"]["people"] == []


@pytest.mark.asyncio
async def test_person_options_search_whole_roster_and_need_settings_permission(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """指定人员的候选：按姓名或工号在全名单里搜得到，不按部门限制；离职的不出现；
    接口与授权管理同一权限（没有系统配置权限 403）。"""
    outside = _rand("兼任部")
    marker = _rand("兼任搜")
    named = await _add_person(db_session, name=marker, department=outside)
    left = await _add_person(
        db_session, name=f"{marker}离职", department=outside, status="离职",
    )
    await db_session.flush()

    by_name = (await client.get(f"{_GRANTS}/person-options?keyword={marker}")).json()["data"]
    assert [p["employee_number"] for p in by_name] == [named]
    assert by_name[0] == {"employee_number": named, "name": marker, "department": outside}
    assert left not in {p["employee_number"] for p in by_name}

    by_number = (await client.get(f"{_GRANTS}/person-options?keyword={named}")).json()["data"]
    assert [p["employee_number"] for p in by_number] == [named]

    # 不传关键词也要有内容（下拉一打开不至于空白），条数受 limit 约束。
    # 候选人由这条用例自己造够 5 个：断言成不成立不该取决于共享库里本来有多少名单人员（全新库也要过）
    for i in range(4):
        await _add_person(db_session, name=f"{marker}候选{i}", department=outside)
    await db_session.flush()
    assert len((await client.get(f"{_GRANTS}/person-options?limit=5")).json()["data"]) == 5

    async def _training_only(user_id: str, db: object) -> set[str]:
        return {"hr:training:read"}

    assert _first_matched_permission(f"{_GRANTS}/person-options", "GET") == "hr:settings:manage"
    from unittest.mock import patch

    with patch("app.platform.permission.deps.get_user_permissions", new=_training_only):
        res = await client.get(f"{_GRANTS}/person-options")
    assert res.status_code == 403, res.text


# ─── 受限账号端到端 ───


async def _seed_named_person_scenario(
    db_session: AsyncSession, test_user: User,
) -> dict[str, str]:
    """标准场景：授权「授权部」+ 品种限定达托一期 + 指定「兼任部」的一个人。

    返回工号：named = 指定的人员（兼任部、品种万古，两道规则都挡得住，靠指定放行）；
    same_dept = 与指定人员同部门的另一个人（没被指定，照旧不可见）；
    matched = 授权部里品种匹配的人；hidden = 授权部里品种不符的人（被品种限定挡住）。
    """
    own, granted, outside = (_rand(n) for n in ("本部门", "授权部", "兼任部"))
    named = await _add_person(
        db_session, name="兼任丙", department=outside, actual_department=outside,
        variety="万古", with_archive=True,
    )
    same_dept = await _add_person(
        db_session, name="兼任丁", department=outside, variety="万古", with_archive=True,
    )
    matched = await _add_person(
        db_session, name="达托甲", department=granted, variety="达托一期", with_archive=True,
    )
    hidden = await _add_person(
        db_session, name="万古乙", department=granted, variety="万古", with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, varieties=["达托一期"],
        employee_numbers=[named],
    ))
    test_user.department = own
    await db_session.flush()
    return {"own": own, "granted": granted, "outside": outside, "named": named,
            "same_dept": same_dept, "matched": matched, "hidden": hidden}


@pytest.mark.asyncio
async def test_named_person_visible_across_departments_in_roster_and_archive(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """受限账号的名单与档案列表：指定的人员跨部门可见（品种也对不上限定），同部门没被指定的人
    不可见，授权部里品种匹配的照常可见、不符的照旧隐藏；筛选选项接口同一口径。"""
    ids = await _seed_named_person_scenario(db_session, test_user)

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        numbers = {r["employee_number"] for r in roster}
        assert {ids["named"], ids["matched"]} <= numbers
        assert ids["same_dept"] not in numbers and ids["hidden"] not in numbers

        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        emp_numbers = {e["employee_number"] for e in employees}
        assert {ids["named"], ids["matched"]} <= emp_numbers
        assert ids["same_dept"] not in emp_numbers and ids["hidden"] not in emp_numbers

        # 档案 / 名单的筛选选项同一口径：指定人员的部门出现在部门选项里（他在列表里，筛得到）
        res = await client.get(f"{_HR}/employees/filter-options")
        assert res.status_code == 200, res.text
        assert ids["outside"] in res.json()["data"]["department"]
        res = await client.get(f"{_ROSTER}/filter-options")
        assert res.status_code == 200, res.text
        assert ids["outside"] in res.json()["data"]["actual_department"]

        # 按部门页签：授权部这条授权里指定的人员算授权部的成员——体现部门在兼任部，也进授权部页签；
        # 被品种限定挡住的人（万古乙）照旧不出现
        roster = (await client.get(
            f"{_ROSTER}?department={ids['granted']}&page_size=200",
        )).json()["data"]
        assert {r["employee_number"] for r in roster} == {ids["matched"], ids["named"]}

        # 「选部门带人」的部门清单同一口径：授权部的人数把指定的人员算上，兼任部不在清单里
        rows = (await client.get(f"{_ROSTER}/departments")).json()["data"]
        assert {row["department"]: row["member_count"] for row in rows} == {ids["granted"]: 3}


@pytest.mark.asyncio
async def test_named_person_single_record_guards(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """单人接口：指定人员的档案详情、名单编辑都放行；同部门没被指定的人照旧 403。"""
    ids = await _seed_named_person_scenario(db_session, test_user)

    with _as_department_scoped_user(test_user):
        assert (await client.get(f"{_HR}/employees/by-number/{ids['named']}")).status_code == 200
        assert (await client.get(f"{_HR}/employees/by-number/{ids['same_dept']}")).status_code == 403

        res = await client.put(f"{_ROSTER}/{ids['named']}", json={"duty": "测试职务"})
        assert res.status_code == 200, res.text
        res = await client.put(f"{_ROSTER}/{ids['same_dept']}", json={"duty": "测试职务"})
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_named_person_rows_in_training_ledger_list(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """按人的台账列表：指定人员的培训台账行出现，同部门没被指定的人不出现。"""
    ids = await _seed_named_person_scenario(db_session, test_user)
    for number in (ids["named"], ids["same_dept"]):
        db_session.add(TrainingLedger(
            employee_number=number, training_date=date(2026, 1, 5),
            training_subject="指定人员测试课程", source_type="manual",
        ))
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        ledgers = (await client.get(f"{_HR}/training-ledgers?page_size=200")).json()["data"]
        ledger_numbers = {row["employee_number"] for row in ledgers}
        assert ids["named"] in ledger_numbers and ids["same_dept"] not in ledger_numbers


def _docx_table_text(content: bytes) -> str:
    """下载到的 docx 里全部表格的单元格文字拼成一串（不依赖列位置）。"""
    from io import BytesIO

    from docx import Document

    doc = Document(BytesIO(content))
    return "".join(cell.text for table in doc.tables for row in table.rows for cell in row.cells)


def _evaluation_stat(content: bytes, label: str) -> str:
    """培训效果评估表统计区：某个栏目（如「参加考核人数」）后面那一格的值。

    一行里合并的格子会重复出现，先压掉连续重复再找栏目名；找不到栏目或它后面没有格子就报错。
    """
    from io import BytesIO

    from docx import Document

    doc = Document(BytesIO(content))
    for row in doc.tables[0].rows:
        cells = [cell.text.strip() for cell in row.cells]
        parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
        for i, part in enumerate(parts[:-1]):
            if part.startswith(label):
                return parts[i + 1]
    raise AssertionError(f"评估表里没有「{label}」这一栏")


@pytest.mark.asyncio
async def test_department_roster_download_includes_named_person(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """按部门下载的花名册带上这条授权里指定的人员：他的体现部门在别的部门，也算这个部门的成员
    （2026-12-16 用户口径：B 部门的管理员要能给兼任过来的张三做本部门的材料）。
    指定人员只算他所在那条授权的部门——这位管理员别的授权部门（没指定他）的花名册不带他。"""
    ids = await _seed_named_person_scenario(db_session, test_user)
    other = _rand("别授权部")
    await _add_person(db_session, name="别部戊", department=other, with_archive=True)
    db_session.add(HrUserDepartmentAccess(user_id=test_user.id, department=other))
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        res = await client.get(f"{_HR}/roster", params={"department": ids["granted"]})
        assert res.status_code == 200, res.text
        text = _docx_table_text(res.content)
        assert "达托甲" in text and "兼任丙" in text
        assert "兼任丁" not in text and "万古乙" not in text

        res = await client.get(f"{_HR}/roster", params={"department": other})
        assert res.status_code == 200, res.text
        text = _docx_table_text(res.content)
        assert "别部戊" in text and "兼任丙" not in text


@pytest.mark.asyncio
async def test_named_person_downloads_training_registration_by_person(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """个人培训登记表按人下载对指定人员放行：授权里的指定人员能下载自己那一页，
    同部门没被指定的人 403（资料下载页「搜一个人下载登记表」走的就是这条路）。"""
    ids = await _seed_named_person_scenario(db_session, test_user)

    with _as_department_scoped_user(test_user):
        res = await client.get(
            f"{_HR}/training-registration", params={"employee_number": ids["named"]},
        )
        assert res.status_code == 200, res.text
        assert "兼任丙" in _docx_table_text(res.content)

        res = await client.get(
            f"{_HR}/training-registration", params={"employee_number": ids["same_dept"]},
        )
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_named_people_only_apply_to_covered_scopes(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """指定人员跟着「可管理内容」走：授权只勾了年度计划时，名单请求（基础项恒生效）能看到指定的人，
    培训台账请求下这条授权连范围都不进，指定的人也不放行。"""
    own, granted, outside = (_rand(n) for n in ("本部门", "授权部", "兼任部"))
    named = await _add_person(
        db_session, name="兼任丙", department=outside, with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(
        user_id=test_user.id, department=granted, scopes=["annual_plan"],
        employee_numbers=[named],
    ))
    db_session.add(TrainingLedger(
        employee_number=named, training_date=date(2026, 1, 5),
        training_subject="指定人员测试课程", source_type="manual",
    ))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        assert named in {r["employee_number"] for r in roster}

        ledgers = (await client.get(f"{_HR}/training-ledgers?page_size=200")).json()["data"]
        assert named not in {row["employee_number"] for row in ledgers}


@pytest.mark.asyncio
async def test_grant_without_named_people_keeps_old_behaviour(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """回归：没选指定人员的授权（存量形态）下，别的部门的人照旧完全看不到。"""
    own, granted, outside = (_rand(n) for n in ("本部门", "授权部", "兼任部"))
    outsider = await _add_person(
        db_session, name="兼任丙", department=outside, with_archive=True,
    )
    db_session.add(HrUserDepartmentAccess(user_id=test_user.id, department=granted))
    test_user.department = own
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        roster = (await client.get(f"{_ROSTER}?page_size=200")).json()["data"]
        assert outsider not in {r["employee_number"] for r in roster}
        employees = (await client.get(f"{_HR}/employees?page_size=200")).json()["data"]
        assert outsider not in {e["employee_number"] for e in employees}
        assert (await client.get(f"{_HR}/employees/by-number/{outsider}")).status_code == 403


@pytest.mark.asyncio
async def test_roster_query_without_scope_ignores_named_people(
    db_session: AsyncSession, test_user: User,
) -> None:
    """名单查询不受限（scoped_departments 为 None）时不拿指定人员过滤：全量范围的人本来就看得全。"""
    outside = _rand("兼任部")
    named = await _add_person(db_session, name="兼任丙", department=outside)
    other = await _add_person(db_session, name="兼任丁", department=outside)
    await db_session.flush()

    rows, _total = await EmployeeSyncService(db_session).training_roster(
        page=1, page_size=1_000_000, scoped_departments=None,
        named_employee_numbers=frozenset({named}),
    )
    assert {named, other} <= {row["employee_number"] for row in rows}


# ─── 按部门取人：指定人员算这条授权部门的成员 ───


async def _grant_without_named_person(
    db_session: AsyncSession, test_user: User,
) -> tuple[str, str]:
    """再给一条没指定人员的授权，部里放一个人：对照「指定的人只算他所在那条授权的部门」。"""
    other = _rand("别授权部")
    member = await _add_person(db_session, name="别部戊", department=other, with_archive=True)
    db_session.add(HrUserDepartmentAccess(user_id=test_user.id, department=other))
    await db_session.flush()
    return other, member


@pytest.mark.asyncio
async def test_department_loaders_treat_named_person_as_member(
    db_session: AsyncSession, test_user: User,
) -> None:
    """SOP 二级表「全量人员」、总表全套材料、厂级二级转训「全量人员」这几处按部门取人的，
    都把这条授权里指定的人员算作该部门的成员（体现部门在别处也带上）；同部门没被指定的人
    不带，这位管理员别的授权部门（没指定他）也不带；全量范围的人没有授权，只认体现部门。"""
    ids = await _seed_named_person_scenario(db_session, test_user)
    other, other_member = await _grant_without_named_person(db_session, test_user)
    scope = await _restricted_scope(db_session, test_user, ids["own"])
    granted = ids["granted"]

    sop_all = await _department_all_personnel(db_session, scope, granted)
    assert {p["employee_number"] for p in sop_all} == {ids["matched"], ids["named"]}
    sop_other = await _department_all_personnel(db_session, scope, other)
    assert {p["employee_number"] for p in sop_other} == {other_member}

    factory_all = await _department_all_trainees(db_session, scope, granted)
    assert {p["employee_number"] for p in factory_all} == {ids["matched"], ids["named"]}

    record_people, _trainers = await _record_trainees(db_session, scope, granted, [granted])
    record_numbers = {p["employee_number"] for p in record_people}
    assert ids["named"] in record_numbers and ids["same_dept"] not in record_numbers
    # 总表材料里主办部门的人显示主办部门：指定的人进来后也显示主办部门
    named_row = next(p for p in record_people if p["employee_number"] == ids["named"])
    assert named_row["department"] == granted
    record_people, _trainers = await _record_trainees(db_session, scope, other, [other])
    assert ids["named"] not in {p["employee_number"] for p in record_people}

    unrestricted = HrAccessContext(
        user=test_user, data_scope="all", department=None, employee_number=None,
    )
    sop_plain = await _department_all_personnel(db_session, unrestricted, granted)
    assert {p["employee_number"] for p in sop_plain} == {ids["matched"], ids["hidden"]}


@pytest.mark.asyncio
async def test_training_registration_by_department_includes_named_person(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """按部门下载个人培训登记表：这条授权里指定的人员也在里面（每人一页）。"""
    ids = await _seed_named_person_scenario(db_session, test_user)

    with _as_department_scoped_user(test_user):
        res = await client.get(
            f"{_HR}/training-registration", params={"department": ids["granted"]},
        )
        assert res.status_code == 200, res.text
        text = _docx_table_text(res.content)
        assert "达托甲" in text and "兼任丙" in text and "兼任丁" not in text


@pytest.mark.asyncio
async def test_leave_counts_include_named_person(
    db_session: AsyncSession, test_user: User,
) -> None:
    """评估表「缺席原因」栏的请假人数：这条授权里指定的人员休病假，算作这个部门的病假人数
    （应到人数算了他，请假人数也得算他）；不带数据范围统计时只认体现部门。"""
    ids = await _seed_named_person_scenario(db_session, test_user)
    scope = await _restricted_scope(db_session, test_user, ids["own"])
    named_row = (await db_session.execute(
        select(TrainingRosterProfile).where(TrainingRosterProfile.employee_number == ids["named"])
    )).scalar_one()
    named_row.work_status = SICK_WORK_STATUS
    await db_session.flush()

    leave = await query_leave_counts(db_session, ids["granted"], hr_scope=scope)
    assert leave.sick == 1
    leave = await query_leave_counts(db_session, ids["granted"])
    assert leave.sick == 0


@pytest.mark.asyncio
async def test_notification_and_signin_leave_notes_count_named_person(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """培训通知 / 签到表上的病产假附注：这条授权里指定的人员休病假，也算这个部门的病假人数。

    业务场景：兼任过来的同事在名单上的员工状态是病假。应到人数把他算作本部门的人，
    通知上的「（病假 x 人、产假 y 人除外）」却不带他——附注和名单对不上。
    """
    ids = await _seed_named_person_scenario(db_session, test_user)
    named_row = (await db_session.execute(
        select(TrainingRosterProfile).where(TrainingRosterProfile.employee_number == ids["named"])
    )).scalar_one()
    named_row.work_status = SICK_WORK_STATUS
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        notification = await client.post(f"{_HR}/training-notification", json={
            "department": ids["granted"], "training_date": "2026-12-15",
            "subject": "岗位操作培训", "trainee_names": ["达托甲"],
        })
        assert notification.status_code == 200, notification.text
        sign_in = await client.post(f"{_HR}/training-sign-in-sheet", json={
            "training_date": "2026-12-15", "department": ids["granted"], "topic": "岗位操作培训",
            "employee_names": ["达托甲"], "employee_departments": {"达托甲": ids["granted"]},
        })
        assert sign_in.status_code == 200, sign_in.text

    assert "病假1人" in _docx_table_text(notification.content)
    assert "病假1人" in _docx_table_text(sign_in.content)


@pytest.mark.asyncio
async def test_evaluation_export_treats_named_person_as_department_member(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """台账管理端导出培训效果评估表：指定的人员算这个部门的成员，成绩和学员名单带上他，接口不 500。

    业务场景：B 部门的培训管理员给兼任过来的同事做本部门的评估表——同事的体现部门在别的部门。
    评估表「从台账统计成绩 / 取学员名单」要 JOIN 台账和培训名单两张表，按部门取人的条件里多了
    「或指定人员」这一支；两张表都有工号列，条件不带表名时 PostgreSQL 报列名歧义，整个接口 500。
    """
    ids = await _seed_named_person_scenario(db_session, test_user)
    db_session.add(TrainingLedger(
        employee_number=ids["named"], training_date=date(2026, 1, 5),
        training_subject="指定人员评估表课程", source_type="manual", assessment_result="95",
    ))
    await db_session.flush()

    with _as_department_scoped_user(test_user):
        res = await client.post(f"{_HR}/training-evaluations/export-admin", data={
            "department": ids["granted"], "training_subject": "指定人员评估表课程",
            "training_date": "2026-01-05",
        })

    assert res.status_code == 200, res.text
    # 指定人员的台账成绩被统计进来：参加考核 1 人、优秀 1 人（他的 95 分）。
    # 没被当成这个部门的成员时这两格是空的（统计区「无成绩时留空」）
    assert _evaluation_stat(res.content, "参加考核人数") == "1"
    assert _evaluation_stat(res.content, "优\n/Excellent") == "1"


@pytest.mark.asyncio
async def test_name_lookup_scope_resolves_named_person(
    db_session: AsyncSession, test_user: User,
) -> None:
    """成绩单里没带工号的人写台账前按姓名在本部门反查工号：这条授权里指定的人员也反查得到
    （问答考核三处 + 考核成绩单两处共用这一个条件）；部门为空时不加部门限制，全量范围只认部门。"""
    ids = await _seed_named_person_scenario(db_session, test_user)
    scope = await _restricted_scope(db_session, test_user, ids["own"])

    sql, params = name_lookup_scope(scope, ids["granted"])
    assert "employee_number = ANY(:dept_named)" in sql
    assert params["dept_named"] == [ids["named"]] and params["dept"] == ids["granted"]
    rows = (await db_session.execute(
        text(
            "SELECT name, employee_number FROM hr.training_roster_profiles "
            "WHERE name = ANY(:names) AND is_deleted = false " + sql + "ORDER BY employee_number"
        ),
        {"names": ["兼任丙", "兼任丁", "达托甲"], **params},
    )).fetchall()
    assert {number for _name, number in rows} == {ids["named"], ids["matched"]}

    assert name_lookup_scope(scope, None) == ("", {})
    unrestricted = HrAccessContext(
        user=test_user, data_scope="all", department=None, employee_number=None,
    )
    sql, params = name_lookup_scope(unrestricted, ids["granted"])
    assert "dept_named" not in params and params["dept"] == ids["granted"]

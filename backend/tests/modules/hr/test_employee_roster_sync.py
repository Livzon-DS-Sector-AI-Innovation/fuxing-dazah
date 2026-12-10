"""员工档案与培训人员名单（TrainingRosterProfile）联动 — 业务规则测试。

名单是培训统计/SOP选人/通知取人的独立口径数据集，但人员状态是动态事实：
员工档案改状态必须即时同步名单行；删除员工同时移出名单；
老厂离职台账（按姓名+部门匹配）与离职记录（按 employee_id 关联）的
创建/删除都要同步名单状态；名单行不存在（或已移出名单）时静默跳过不报错。
"""

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, OffboardingRecord, TrainingRosterProfile
from app.modules.hr.schemas import (
    DepartureRecordCreate,
    EmployeeUpdate,
    OffboardingRecordCreate,
)
from app.modules.hr.service import (
    DepartureRecordService,
    EmployeeService,
    OffboardingRecordService,
)
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import make_employee


async def _roster_of(db: AsyncSession, employee_number: str) -> TrainingRosterProfile | None:
    """取该工号未软删的名单行。"""
    return (await db.execute(
        select(TrainingRosterProfile).where(
            TrainingRosterProfile.employee_number == employee_number,
            TrainingRosterProfile.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def test_create_employee_puts_person_on_roster(db_session: AsyncSession) -> None:
    """新建员工自动进入培训名单（复制档案初值），名单状态默认「在岗」。"""
    emp = await make_employee(db_session, name="进名单员工")
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.name == emp.name
    assert roster.department == emp.department
    assert roster.work_status == "在岗"


async def test_update_employee_status_syncs_roster(db_session: AsyncSession) -> None:
    """档案改人员状态即时同步名单：离职的人不能继续出现在培训名单口径里
    （同步未启用时没有定时对账兜底，必须状态变更处即时同步）。"""
    emp = await make_employee(db_session, name="状态同步员工")

    svc = EmployeeService(db_session)
    await svc.update_employee(emp.id, EmployeeUpdate(status="离职"))
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == "离职"

    # 状态再改回（误操作恢复）→ 名单跟着回「在职」
    await svc.update_employee(emp.id, EmployeeUpdate(status="在职"))
    await db_session.refresh(roster)
    assert roster.status == "在职"


async def test_update_other_fields_keeps_roster_status(db_session: AsyncSession) -> None:
    """改非状态字段（如岗位）不动名单的人员状态——名单状态只跟档案状态联动。"""
    emp = await make_employee(db_session, name="只改岗位员工")
    svc = EmployeeService(db_session)
    await svc.update_employee(emp.id, EmployeeUpdate(position="质检员"))

    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == emp.status


async def test_delete_employee_removes_roster_row(db_session: AsyncSession) -> None:
    """删除员工（软删档案）同时把名单行移出（人员增减语义，不等定时对账兜底）。"""
    emp = await make_employee(db_session, name="被移出员工")
    assert await _roster_of(db_session, emp.employee_number) is not None

    svc = EmployeeService(db_session)
    await svc.delete_employee(emp.id)
    assert await _roster_of(db_session, emp.employee_number) is None


async def test_departure_record_create_and_delete_sync_roster(db_session: AsyncSession) -> None:
    """老厂离职台账按姓名+部门匹配员工：创建离职台账 → 档案与名单同步「离职」；
    删除离职台账 → 员工复职并同步名单「在职」。"""
    dept = _rand("离职同步部")
    emp = await make_employee(db_session, name="台账离职员工", department=dept)

    dep_svc = DepartureRecordService(db_session)
    record = await dep_svc.create_record(DepartureRecordCreate(
        name=emp.name, department=dept, position=emp.position,
    ))
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == "离职"

    await dep_svc.delete_record(record.id)
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == "在职"


async def test_offboarding_record_create_and_delete_sync_roster(db_session: AsyncSession) -> None:
    """离职记录按 employee_id 关联：创建 → 名单「离职」；删除 → 名单恢复「在职」
    （与离职台账流程对称）。"""
    emp = await make_employee(db_session, name="记录离职员工")
    svc = OffboardingRecordService(db_session)

    record = await svc.create_record(OffboardingRecordCreate(
        employee_id=emp.id, offboarding_date=date.today(),
    ))
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == "离职"

    await svc.delete_record(record.id)
    roster = await _roster_of(db_session, emp.employee_number)
    assert roster is not None
    assert roster.status == "在职"


async def test_missing_or_removed_roster_row_is_tolerated(db_session: AsyncSession) -> None:
    """名单行不存在或已被移出名单（软删）时，离职/复职联动静默跳过——
    名单不是每个员工都有（历史同步缺行），联动不能因此报错中断。"""
    dept = _rand("无名单部")
    no_roster = Employee(
        employee_number=_rand("NOROS"), name="无名单员工", department=dept,
        position="操作工", status="在职", hire_date=date.today(),
    )
    removed = await make_employee(db_session, name="已移名单员工", department=dept)
    # 模拟该员工已不在名单上（名单行被软删），员工档案仍活跃
    (await db_session.execute(
        select(TrainingRosterProfile).where(
            TrainingRosterProfile.employee_number == removed.employee_number,
        )
    )).scalars().one().is_deleted = True
    await db_session.flush()

    dep_svc = DepartureRecordService(db_session)
    record = await dep_svc.create_record(DepartureRecordCreate(
        name=no_roster.name, department=dept, position=no_roster.position,
    ))
    await dep_svc.delete_record(record.id)

    svc = EmployeeService(db_session)
    await svc.update_employee(removed.id, EmployeeUpdate(status="离职"))

    # 都能走到这里且员工状态被正常维护
    refreshed = await svc.get_employee(removed.id)
    assert refreshed.status == "离职"
    assert await _roster_of(db_session, no_roster.employee_number) is None


async def test_offboarding_record_survives_employee_without_roster(db_session: AsyncSession) -> None:
    """离职记录链路对没有名单行的员工同样不报错（创建/删除离职记录全程）。"""
    emp = Employee(
        employee_number=_rand("NOROS2"), name="无名单离职员工", department="无名单部",
        position="操作工", status="在职", hire_date=date.today(),
    )
    db_session.add(emp)
    await db_session.flush()

    svc = OffboardingRecordService(db_session)
    record = await svc.create_record(OffboardingRecordCreate(
        employee_id=emp.id, offboarding_date=date.today(),
    ))
    record_id = record.id

    await svc.delete_record(record_id)
    # 删除走裸 SQL：直接查库确认行已物理删除
    gone = (await db_session.execute(
        select(OffboardingRecord).where(OffboardingRecord.id == record_id)
    )).scalar_one_or_none()
    assert gone is None

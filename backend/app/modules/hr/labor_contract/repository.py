"""劳动合同数据读写：只做查询与持久化，不含业务语义判断。"""

from datetime import date
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.labor_contract.models import ContractArchiveVersion, LaborContract
from app.modules.hr.models import DepartureRecord, Employee

# 台账人群口径（两本台账不交叉）：在职台账只放在职人员合同，离职人员合同归离职台账
POPULATION_IN_SERVICE = "in_service"
POPULATION_DEPARTED = "departed"
POPULATION_ALL = "all"


def departed_expr() -> ColumnElement[bool]:
    """「已离职」判定：有未删除的离职记录，或员工档案状态为离职。

    离职人员通常已不在员工档案里（本地 195 个离职人员 0 个在档），只看档案状态
    会漏；离职办理一发起即建离职记录，此时合同即归入离职台账、退出在职台账。
    只用于合同行；员工档案行用 employee_departed_expr。
    """
    has_departure = exists().where(
        DepartureRecord.employee_number == LaborContract.employee_number,
        DepartureRecord.is_deleted.is_(False),
    )
    emp_left = exists().where(
        Employee.employee_number == LaborContract.employee_number,
        Employee.is_deleted.is_(False),
        Employee.status == "离职",
    )
    return or_(has_departure, emp_left)


def employee_departed_expr() -> ColumnElement[bool]:
    """员工档案行的「已离职」判定，口径同 departed_expr：档案状态为离职，或有未删除的离职记录。

    不能拿 departed_expr 换个工号列来用：它里面「档案状态为离职」那段是对另一张表的关联子查询，
    外层换成员工档案自己后关联不上，会变成「表里只要有离职人员就全员算离职」。
    """
    has_departure = exists().where(
        DepartureRecord.employee_number == Employee.employee_number,
        DepartureRecord.is_deleted.is_(False),
    )
    return or_(Employee.status == "离职", has_departure)


def population_conds(population: str) -> list[ColumnElement[bool]]:
    """台账人群条件：in_service 在职 / departed 离职 / all 全部（始终排除软删行）。"""
    conds: list[ColumnElement[bool]] = [LaborContract.is_deleted.is_(False)]
    if population == POPULATION_IN_SERVICE:
        conds.append(not_(departed_expr()))
    elif population == POPULATION_DEPARTED:
        conds.append(departed_expr())
    return conds


def latest_of_employee_expr() -> ColumnElement[bool]:
    """「这位员工签订次数最高的一份合同」：到期提示只看每人最新的一份。"""
    later = LaborContract.__table__.alias()
    return ~exists().where(
        later.c.employee_number == LaborContract.employee_number,
        later.c.is_deleted.is_(False),
        later.c.seq_no > LaborContract.seq_no,
    )


async def get(db: AsyncSession, contract_id: UUID) -> LaborContract | None:
    return (await db.execute(
        select(LaborContract).where(
            LaborContract.id == contract_id,
            LaborContract.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def list_by_employee(
    db: AsyncSession, employee_number: str
) -> list[LaborContract]:
    """某工号全部合同（按签订次数升序），供详情履历与「历次合同」聚合。"""
    rows = (await db.execute(
        select(LaborContract).where(
            LaborContract.employee_number == employee_number,
            LaborContract.is_deleted.is_(False),
        ).order_by(LaborContract.seq_no.asc())
    )).scalars().all()
    return list(rows)


async def list_page(
    db: AsyncSession,
    *,
    departments: frozenset[str] | None = None,
    keyword: str | None = None,
    expiring_within_days: int | None = None,
    employee_number: str | None = None,
    population: str = POPULATION_IN_SERVICE,
    visible_employee_numbers: frozenset[str] | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[int, list[LaborContract]]:
    """台账分页查询。departments 为 None 表示不限部门（HR 全量）。

    employee_number：self_only 数据范围按工号收敛到本人；
    population：in_service（缺省，在职台账）/ departed（离职人员合同）/ all（全部）；
    visible_employee_numbers：品种限定可见工号集（None=不限，同 apply_list_scope 口径）；
    expiring_within_days：每人最新一份合同的到期日落在 [今天, 今天 + N 天]——
    旧合同到期日再近也不再续签，不算到期。按到期日排序时才带这个条件。
    """
    conds = population_conds(population)
    if departments is not None:
        if not departments:
            return 0, []
        conds.append(LaborContract.department.in_(departments))
    if visible_employee_numbers is not None:
        from app.modules.hr.employee_sync.variety_scope import number_visible_condition

        conds.append(number_visible_condition(
            LaborContract.employee_number, visible_employee_numbers,
        ))
    if keyword:
        kw = f"%{keyword.strip()}%"
        conds.append(or_(
            LaborContract.name.ilike(kw),
            LaborContract.employee_number.ilike(kw),
        ))
    if employee_number:
        conds.append(LaborContract.employee_number == employee_number)
    if expiring_within_days is not None:
        today = date.today()
        deadline = today.fromordinal(today.toordinal() + expiring_within_days)
        conds.append(LaborContract.end_date.is_not(None))
        conds.append(LaborContract.end_date >= today)
        conds.append(LaborContract.end_date <= deadline)
        conds.append(latest_of_employee_expr())

    total = (await db.execute(
        select(func.count()).select_from(LaborContract).where(*conds)
    )).scalar_one()
    # 平时按人归拢（同一员工的合同挨着、最新一份在前）；看到期时按到期日从近到远
    ordering = (
        (LaborContract.end_date.asc(), LaborContract.employee_number.asc())
        if expiring_within_days is not None else
        (LaborContract.employee_number.asc(), LaborContract.seq_no.desc())
    )
    rows = (await db.execute(
        select(LaborContract).where(*conds)
        .order_by(*ordering)
        .offset(offset).limit(limit)
    )).scalars().all()
    return int(total), list(rows)


async def list_latest_in_service(db: AsyncSession) -> list[LaborContract]:
    """每位在职人员签订次数最高的那份合同（含无固定期限的）：到期提醒按人只看最新的一份。"""
    rows = (await db.execute(
        select(LaborContract).where(
            *population_conds(POPULATION_IN_SERVICE), latest_of_employee_expr(),
        )
    )).scalars().all()
    return list(rows)


async def list_in_service_with_contract_end(db: AsyncSession) -> list[Employee]:
    """员工档案里填了合同结束日期、且未离职的员工（离职判定同合同台账）：
    电子合同档案里没有的人，到期提醒按员工档案的「合同期」算。"""
    rows = (await db.execute(
        select(Employee).where(
            Employee.is_deleted.is_(False),
            Employee.contract_end_date.is_not(None),
            not_(employee_departed_expr()),
        )
    )).scalars().all()
    return list(rows)


async def max_seq_by_employee(
    db: AsyncSession, employee_numbers: list[str],
) -> dict[str, int]:
    """每人签订次数最高的合同 ID → 供列表标记「这是这个人最新的一份合同」。"""
    if not employee_numbers:
        return {}
    rows = (await db.execute(
        select(LaborContract.employee_number, func.max(LaborContract.seq_no))
        .where(
            LaborContract.employee_number.in_(employee_numbers),
            LaborContract.is_deleted.is_(False),
        )
        .group_by(LaborContract.employee_number)
    )).all()
    return {number: int(seq) for number, seq in rows}


async def get_by_employee_seq(
    db: AsyncSession, employee_number: str, seq_no: int
) -> LaborContract | None:
    """同工号同签订次数的合同（部分唯一索引的业务侧防御）。"""
    return (await db.execute(
        select(LaborContract).where(
            LaborContract.employee_number == employee_number,
            LaborContract.seq_no == seq_no,
            LaborContract.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def get_employee(db: AsyncSession, employee_number: str) -> Employee | None:
    """按工号取员工档案（含离职）。"""
    return (await db.execute(
        select(Employee).where(
            Employee.employee_number == employee_number,
            Employee.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def map_employees_by_numbers(
    db: AsyncSession, employee_numbers: list[str],
) -> dict[str, Employee]:
    """按工号批量取员工档案，返回 {工号: Employee}。"""
    if not employee_numbers:
        return {}
    rows = (await db.execute(
        select(Employee).where(
            Employee.employee_number.in_(employee_numbers),
            Employee.is_deleted.is_(False),
        )
    )).scalars().all()
    return {e.employee_number: e for e in rows}


async def search_employees(
    db: AsyncSession, keyword: str, *, limit: int = 20,
) -> list[Employee]:
    """按姓名 / 工号搜在职员工（批量导入核对页补选用）。"""
    kw = f"%{(keyword or '').strip()}%"
    rows = (await db.execute(
        select(Employee).where(
            Employee.is_deleted.is_(False),
            Employee.status != "离职",
            or_(Employee.name.ilike(kw), Employee.employee_number.ilike(kw)),
        ).order_by(Employee.employee_number.asc()).limit(limit)
    )).scalars().all()
    return list(rows)


async def find_employees_by_id_card(
    db: AsyncSession, id_card: str,
) -> list[Employee]:
    """按身份证号找人（批量导入识别结果对人的首选依据）。"""
    rows = (await db.execute(
        select(Employee).where(
            Employee.id_card == id_card,
            Employee.is_deleted.is_(False),
        )
    )).scalars().all()
    return list(rows)


async def find_employees_by_name(db: AsyncSession, name: str) -> list[Employee]:
    """按姓名找人（同名多人时交给核对页选）。"""
    rows = (await db.execute(
        select(Employee).where(
            Employee.name == name,
            Employee.is_deleted.is_(False),
        ).order_by(Employee.status.asc(), Employee.employee_number.asc())
    )).scalars().all()
    return list(rows)


async def all_employee_numbers(db: AsyncSession) -> set[str]:
    """全部未删员工工号（文件名里的工号段要命中已知工号才算数）。"""
    rows = (await db.execute(
        select(Employee.employee_number).where(Employee.is_deleted.is_(False))
    )).scalars().all()
    return set(rows)


async def map_left_employees(db: AsyncSession, employee_numbers: list[str]) -> set[str]:
    """档案状态为「离职」的工号集合（批量）。"""
    if not employee_numbers:
        return set()
    rows = (await db.execute(
        select(Employee.employee_number).where(
            Employee.employee_number.in_(employee_numbers),
            Employee.is_deleted.is_(False),
            Employee.status == "离职",
        )
    )).scalars().all()
    return set(rows)


async def map_departed(db: AsyncSession, employee_numbers: list[str]) -> set[str]:
    """批量「已离职」判定（口径同 departed_expr）：有未删除的离职记录，或档案状态为离职。

    两次查询覆盖一批工号，供批量导入/推算次数这类逐人判定的场景避免 N+1。
    """
    if not employee_numbers:
        return set()
    departed = set(await map_left_employees(db, employee_numbers))
    rows = (await db.execute(
        select(DepartureRecord.employee_number).where(
            DepartureRecord.employee_number.in_(employee_numbers),
            DepartureRecord.is_deleted.is_(False),
        )
    )).scalars().all()
    return departed | {number for number in rows if number}


async def is_departed(db: AsyncSession, employee_number: str) -> bool:
    """单个工号的「已离职」判定（口径同 departed_expr）。"""
    return employee_number in await map_departed(db, [employee_number])


async def map_contracts_for_numbers(
    db: AsyncSession, employee_numbers: list[str]
) -> dict[str, list[LaborContract]]:
    """多工号合同批量聚合（按签订次数升序），返回 {工号: [合同]}；聚合视图免 N+1。"""
    result: dict[str, list[LaborContract]] = {n: [] for n in employee_numbers}
    if not employee_numbers:
        return result
    rows = (await db.execute(
        select(LaborContract).where(
            LaborContract.employee_number.in_(employee_numbers),
            LaborContract.is_deleted.is_(False),
        ).order_by(LaborContract.seq_no.asc())
    )).scalars().all()
    for contract in rows:
        result.setdefault(contract.employee_number, []).append(contract)
    return result


# ─── 扫描件版本 ───


async def list_versions(
    db: AsyncSession, contract_id: UUID
) -> list[ContractArchiveVersion]:
    """某份合同的全部扫描件版本（新→旧）。"""
    rows = (await db.execute(
        select(ContractArchiveVersion).where(
            ContractArchiveVersion.contract_id == contract_id,
            ContractArchiveVersion.is_deleted.is_(False),
        ).order_by(ContractArchiveVersion.version_no.desc())
    )).scalars().all()
    return list(rows)


async def get_version(
    db: AsyncSession, version_id: UUID
) -> ContractArchiveVersion | None:
    return (await db.execute(
        select(ContractArchiveVersion).where(
            ContractArchiveVersion.id == version_id,
            ContractArchiveVersion.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def get_current_version(
    db: AsyncSession, contract_id: UUID
) -> ContractArchiveVersion | None:
    return (await db.execute(
        select(ContractArchiveVersion).where(
            ContractArchiveVersion.contract_id == contract_id,
            ContractArchiveVersion.is_current.is_(True),
            ContractArchiveVersion.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def max_version_no(db: AsyncSession, contract_id: UUID) -> int:
    return int((await db.execute(
        select(func.max(ContractArchiveVersion.version_no)).where(
            ContractArchiveVersion.contract_id == contract_id,
            ContractArchiveVersion.is_deleted.is_(False),
        )
    )).scalar_one() or 0)

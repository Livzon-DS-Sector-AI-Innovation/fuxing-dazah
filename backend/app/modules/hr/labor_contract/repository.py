"""劳动合同数据读写：只做查询与持久化，不含业务语义判断。"""

from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    ScalarSelect,
    Uuid,
    case,
    cast,
    exists,
    func,
    literal,
    not_,
    null,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.hr.labor_contract.models import (
    ContractArchiveVersion,
    ContractRenewal,
    LaborContract,
)
from app.modules.hr.models import DepartureRecord, Employee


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


def roster_has_contract_period_expr() -> ColumnElement[bool]:
    """员工档案里「登记了合同期」：起始日、结束日期任一有值。

    档案里没有合同类型，结束日期为空就是无固定期限，这些人照样出档案行（不能只认有结束日期的）；
    起止都没填的没有合同期可展示，不出。单条判定用同口径的 has_roster_contract_period。
    """
    return or_(
        Employee.contract_start_date.is_not(None),
        Employee.contract_end_date.is_not(None),
    )


def has_roster_contract_period(employee: Employee) -> bool:
    """单个员工档案有没有登记合同期，口径同 roster_has_contract_period_expr。"""
    return (
        employee.contract_start_date is not None
        or employee.contract_end_date is not None
    )


def in_service_conds() -> list[ColumnElement[bool]]:
    """在职台账条件：未软删且未离职（两本台账不交叉，离职人员合同归离职台账）。"""
    return [LaborContract.is_deleted.is_(False), not_(departed_expr())]


def latest_of_employee_expr() -> ColumnElement[bool]:
    """「这位员工签订次数最高的一份合同」：到期提示只看每人最新的一份。"""
    later = LaborContract.__table__.alias()
    return ~exists().where(
        later.c.employee_number == LaborContract.employee_number,
        later.c.is_deleted.is_(False),
        later.c.seq_no > LaborContract.seq_no,
    )


# ─── 合同状态（每人最新一份合同的现算结果，不落库）───


def active_renewal_status_expr(
    employee_number: InstrumentedAttribute[str] | ColumnElement[str],
) -> ScalarSelect[str]:
    """这位员工未结束的续签记录的状态（至多一条，唯一索引保证）；没有为 NULL。"""
    return (
        select(ContractRenewal.status)
        .where(
            ContractRenewal.employee_number == employee_number,
            ContractRenewal.is_deleted.is_(False),
            ContractRenewal.status.in_(ContractRenewal.OPEN_STATUSES),
        )
        .limit(1)
        .scalar_subquery()
    )


def contract_status_expr(
    employee_number: InstrumentedAttribute[str] | ColumnElement[str],
    end_date: InstrumentedAttribute[date | None] | ColumnElement[date | None],
    *,
    today: date,
) -> ColumnElement[str]:
    """合同状态，从上到下命中即止：续签中 > 终止 > 未续签（已过到期日）> 正常（含无固定期限）。

    台账的显示、状态筛选和详情都只用这一份表达式，「筛出来的」和「显示的」不会不一致。
    """
    renewal_status = active_renewal_status_expr(employee_number)
    return case(
        (renewal_status.in_(ContractRenewal.RENEWING_STATUSES), LaborContract.STATUS_RENEWING),
        (renewal_status.in_(ContractRenewal.ENDING_STATUSES), LaborContract.STATUS_TERMINATED),
        (end_date < today, LaborContract.STATUS_UNRENEWED),
        else_=LaborContract.STATUS_NORMAL,
    )


async def get(
    db: AsyncSession, contract_id: UUID, *, for_update: bool = False,
) -> LaborContract | None:
    stmt = select(LaborContract).where(
        LaborContract.id == contract_id,
        LaborContract.is_deleted.is_(False),
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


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


@dataclass(frozen=True, slots=True)
class LedgerRef:
    """台账里的一行指向哪里：电子合同行指向合同 id，档案行只有工号。"""

    source: str
    id: UUID | None
    employee_number: str
    #: 这位员工的合同状态（contract_status_expr 的结果）；历史合同行上的值没有意义，不外露
    contract_status: str


async def list_ledger_page(
    db: AsyncSession,
    *,
    departments: frozenset[str] | None = None,
    keyword: str | None = None,
    expiring_within_days: int | None = None,
    contract_status: str | None = None,
    employee_number: str | None = None,
    visible_employee_numbers: frozenset[str] | None = None,
    restricted_departments: frozenset[str] = frozenset(),
    scoped_departments: frozenset[str] | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[int, list[LedgerRef]]:
    """在职劳动合同台账：电子合同 + 员工档案合同期（按员工去重）。

    员工档案只有第一次合同的起止日期，续签不会写回档案，所以只给没有任何未删除
    电子合同的员工补一条「员工档案合同期」虚拟行；有电子合同的员工不再出档案行。
    档案里登记了合同期的都算（见 roster_has_contract_period_expr），结束日期为空的
    无固定期限也在内；无固定期限没有到期日，进不了到期筛选，状态算「正常」。
    两个来源先各自套同样的筛选条件再 UNION ALL，总数、排序、分页都以合并后的行算。
    visible_employee_numbers：品种限定可见工号集（None=不限，同 apply_list_scope 口径），
    电子合同行和档案行都按它收窄；不在培训名单上的人按「档案部门 ∈ scoped 且
    ∉ restricted（带品种限定的范围部门）」判——与单人详情 _archive_visible 同源
    （review 2nd-2：合同行是部门快照，只判 ∉ restricted 会把档案调出范围的人留在
    列表、点详情 403）。
    contract_status：按合同状态筛选（正常 / 续签中 / 未续签 / 终止）。状态是每位员工的，
    所以只出每人最新的一份（与到期筛选同理）。
    """
    if departments is not None and not departments:
        return 0, []
    kw = f"%{(keyword or '').strip()}%" if keyword else None
    today = date.today()
    deadline = today + timedelta(days=expiring_within_days) if expiring_within_days is not None else None
    # 品种限定：电子合同行、档案行两个来源都要按可见工号收窄
    from app.modules.hr.employee_sync.variety_scope import number_visible_condition

    contract_conds = in_service_conds()
    if departments is not None:
        contract_conds.append(LaborContract.department.in_(departments))
    if visible_employee_numbers is not None:
        # 名单外的人按「当前员工档案部门」判（与档案行、单人详情 person_visible 同源）：
        # 合同行自带的 department 是签合同时的部门快照，员工后来调进受限部门时它还是旧部门，
        # 按它判会让列表和详情一个显示一个 403
        employee_department_now = (
            select(Employee.department)
            .where(
                Employee.employee_number == LaborContract.employee_number,
                Employee.is_deleted.is_(False),
            )
            .limit(1)
            .correlate(LaborContract)
            .scalar_subquery()
        )
        contract_conds.append(number_visible_condition(
            LaborContract.employee_number, visible_employee_numbers,
            department_column=employee_department_now,
            restricted_departments=restricted_departments,
            scoped_departments=scoped_departments,
        ))
    if kw:
        contract_conds.append(or_(
            LaborContract.name.ilike(kw),
            LaborContract.employee_number.ilike(kw),
        ))
    if employee_number:
        contract_conds.append(LaborContract.employee_number == employee_number)
    if deadline is not None:
        contract_conds.extend([
            LaborContract.end_date.is_not(None),
            LaborContract.end_date >= today,
            LaborContract.end_date <= deadline,
            latest_of_employee_expr(),
        ])
    contract_status_col = contract_status_expr(
        LaborContract.employee_number, LaborContract.end_date, today=today,
    )
    if contract_status is not None:
        contract_conds.extend([
            contract_status_col == contract_status,
            latest_of_employee_expr(),
        ])
    contract_branch = select(
        literal(LaborContract.SOURCE_CONTRACT).label("source"),
        LaborContract.id.label("id"),
        LaborContract.employee_number.label("employee_number"),
        LaborContract.end_date.label("end_date"),
        LaborContract.seq_no.label("seq_no"),
        contract_status_col.label("contract_status"),
    ).where(*contract_conds)

    roster_conds: list[ColumnElement[bool]] = [
        Employee.is_deleted.is_(False),
        roster_has_contract_period_expr(),
        not_(employee_departed_expr()),
        ~exists().where(
            LaborContract.employee_number == Employee.employee_number,
            LaborContract.is_deleted.is_(False),
        ),
    ]
    if departments is not None:
        roster_conds.append(Employee.department.in_(departments))
    if visible_employee_numbers is not None:
        roster_conds.append(number_visible_condition(
            Employee.employee_number, visible_employee_numbers,
            department_column=Employee.department,
            restricted_departments=restricted_departments,
            scoped_departments=scoped_departments,
        ))
    if kw:
        roster_conds.append(or_(
            Employee.name.ilike(kw),
            Employee.employee_number.ilike(kw),
        ))
    if employee_number:
        roster_conds.append(Employee.employee_number == employee_number)
    if deadline is not None:
        roster_conds.extend([
            Employee.contract_end_date.is_not(None),  # 无固定期限的没有到期日
            Employee.contract_end_date >= today,
            Employee.contract_end_date <= deadline,
        ])
    roster_status_col = contract_status_expr(
        Employee.employee_number, Employee.contract_end_date, today=today,
    )
    if contract_status is not None:
        roster_conds.append(roster_status_col == contract_status)
    roster_branch = select(
        literal(LaborContract.SOURCE_EMPLOYEE_ARCHIVE).label("source"),
        cast(null(), Uuid).label("id"),
        Employee.employee_number.label("employee_number"),
        Employee.contract_end_date.label("end_date"),
        literal(0).label("seq_no"),
        roster_status_col.label("contract_status"),
    ).where(*roster_conds)

    ledger = contract_branch.union_all(roster_branch).subquery()
    total = (await db.execute(
        select(func.count()).select_from(ledger)
    )).scalar_one()
    ordering = (
        (ledger.c.end_date.asc(), ledger.c.employee_number.asc())
        if deadline is not None else
        (ledger.c.employee_number.asc(), ledger.c.seq_no.desc())
    )
    rows = (await db.execute(
        select(ledger).order_by(*ordering).offset(offset).limit(limit)
    )).all()
    return int(total), [
        LedgerRef(
            source=row.source, id=row.id, employee_number=row.employee_number,
            contract_status=row.contract_status,
        )
        for row in rows
    ]


async def ledger_status_of(db: AsyncSession, employee_number: str) -> str | None:
    """这位员工在职台账首行（最新一份合同或员工档案合同期）的合同状态；不在在职台账里为 None。"""
    _, refs = await list_ledger_page(db, employee_number=employee_number, limit=1)
    return refs[0].contract_status if refs else None


async def list_by_ids(db: AsyncSession, contract_ids: list[UUID]) -> list[LaborContract]:
    """按 id 批量取未删除合同（台账分页后回表序列化）。"""
    if not contract_ids:
        return []
    rows = (await db.execute(
        select(LaborContract).where(
            LaborContract.id.in_(contract_ids),
            LaborContract.is_deleted.is_(False),
        )
    )).scalars().all()
    return list(rows)


async def list_latest_in_service(db: AsyncSession) -> list[LaborContract]:
    """每位在职人员签订次数最高的那份合同（含无固定期限的）：到期提醒按人只看最新的一份。"""
    rows = (await db.execute(
        select(LaborContract).where(
            *in_service_conds(), latest_of_employee_expr(),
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


# ─── 续签记录 ───


async def get_renewal(
    db: AsyncSession, renewal_id: UUID, *, for_update: bool = False,
) -> ContractRenewal | None:
    stmt = select(ContractRenewal).where(
        ContractRenewal.id == renewal_id,
        ContractRenewal.is_deleted.is_(False),
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def map_open_renewals(
    db: AsyncSession, employee_numbers: list[str], *, for_update: bool = False,
) -> dict[str, ContractRenewal]:
    """一批工号各自未结束的续签记录，返回 {工号: 记录}；没有的不在结果里（每人至多一条）。"""
    if not employee_numbers:
        return {}
    stmt = select(ContractRenewal).where(
        ContractRenewal.employee_number.in_(employee_numbers),
        ContractRenewal.is_deleted.is_(False),
        ContractRenewal.status.in_(ContractRenewal.OPEN_STATUSES),
    )
    if for_update:
        stmt = stmt.with_for_update()
    rows = (await db.execute(stmt)).scalars().all()
    return {r.employee_number: r for r in rows}


async def open_renewal_for_employee(
    db: AsyncSession, employee_number: str, *, for_update: bool = False,
) -> ContractRenewal | None:
    return (
        await map_open_renewals(db, [employee_number], for_update=for_update)
    ).get(employee_number)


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

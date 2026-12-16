"""劳动合同业务服务：期限规则、签订次数缺省推算、录入 / 编辑 / 删除。

合同是电子档案：落库的起止日期一律以合同实际日期为准，期限只是这些日期的归纳标签；
公司期限规则（第 1 次 3 年、第 2 次 6 年、第 3 次起无固定期限）只用来给新签合同的
表单带出缺省值。续签的过程（发起 → 负责人确认 → 通知签约）在 renewal.py，这里只在
合同落库后顺手给它收尾。职责边界：路由只收参；repository 只读写；本层负责业务规则与
跨表校验。SQLAlchemy async 铁律：INSERT flush 返回即可；UPDATE 后 flush 再按主键重查。
"""

import logging
from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, DuplicateException, NotFoundException
from app.modules.hr.labor_contract import archive_service, renewal, seq_inference
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import LaborContract

logger = logging.getLogger(__name__)


# ─── 期限规则（新签合同表单的缺省值）───


def term_for_seq(seq_no: int) -> tuple[str, int | None]:
    """按签订次数给出规则期限的类型与年数。seq 从 1 起算。"""
    if seq_no <= 1:
        return LaborContract.TERM_FIXED_3Y, 3
    if seq_no == 2:
        return LaborContract.TERM_FIXED_6Y, 6
    return LaborContract.TERM_OPEN, None


def compute_end_date(start_date: date, term_type: str, term_years: int | None) -> date | None:
    """自合同起始日起算规则到期日；无固定期限返回 None。闰日落到 2/28。"""
    if term_type == LaborContract.TERM_OPEN:
        return None
    years = {
        LaborContract.TERM_FIXED_3Y: 3,
        LaborContract.TERM_FIXED_6Y: 6,
    }.get(term_type, term_years or 0)
    if years <= 0:
        raise AppException(message="固定期限年数必须大于 0")
    try:
        return start_date.replace(year=start_date.year + years)
    except ValueError:  # 2/29 → 平年
        return start_date.replace(year=start_date.year + years, day=28, month=2)


def next_term_preview(seq_no: int) -> str:
    """录入表单展示用：本次签订类型与次数（如「第二次续签 · 6 年」）。"""
    term_type, years = term_for_seq(seq_no)
    label = LaborContract.TERM_LABELS[term_type] if term_type != LaborContract.TERM_FIXED else f"{years} 年"
    order = "第一次签订" if seq_no <= 1 else ("第二次续签" if seq_no == 2 else f"第 {seq_no} 次续签")
    return f"{order} · {label}"


def term_from_dates(start_date: date, end_date: date | None) -> tuple[str, int | None]:
    """按合同实际起止日期归纳米期限：没有到期日即无固定期限；整 3 / 6 年记标准期限，
    其余固定期限记实际年数（不足一年不记年数）。"""
    if end_date is None:
        return LaborContract.TERM_OPEN, None
    raw_years = (end_date - start_date).days / 365.25
    if raw_years < 1:
        return LaborContract.TERM_FIXED, None
    years = round(raw_years)
    if years == 3:
        return LaborContract.TERM_FIXED_3Y, 3
    if years == 6:
        return LaborContract.TERM_FIXED_6Y, 6
    return LaborContract.TERM_FIXED, years


def validate_period(start_date: date, end_date: date | None) -> None:
    """到期日可以没有（无固定期限），有就必须晚于起始日。"""
    if end_date is not None and end_date <= start_date:
        raise AppException(message="合同到期日应晚于起始日（无固定期限的不填到期日）")


# ─── 查询装配 ───


async def get_or_404(db: AsyncSession, contract_id: UUID) -> LaborContract:
    contract = await repo.get(db, contract_id)
    if not contract:
        raise NotFoundException("劳动合同", str(contract_id))
    return contract


async def contract_history(db: AsyncSession, contract: LaborContract) -> list[LaborContract]:
    return await repo.list_by_employee(db, contract.employee_number)


async def is_latest(db: AsyncSession, contract: LaborContract) -> bool:
    """是不是这位员工签订次数最高的一份（到期提示只看它）。"""
    latest = await repo.max_seq_by_employee(db, [contract.employee_number])
    return latest.get(contract.employee_number) == contract.seq_no


async def default_seq_no(
    db: AsyncSession, *, employee_number: str, start_date: date, end_date: date | None,
) -> int:
    """新录一份合同的缺省签订次数：放进这位员工已有的合同时间线里推（规则见 seq_inference）。"""
    employee = await repo.get_employee(db, employee_number)
    prior = await repo.list_by_employee(db, employee_number)
    return seq_inference.default_seq_no(
        prior, start_date=start_date, end_date=end_date,
        hire_date=employee.hire_date if employee else None,
    )


async def preview_entry(
    db: AsyncSession, *, employee_number: str, start_date: date,
) -> dict[str, object]:
    """录入预推：缺省签订次数、规则期限与到期日（表单的缺省值，均可改）。"""
    employee = await repo.get_employee(db, employee_number)
    if not employee:
        raise NotFoundException("员工档案", f"工号 {employee_number}")
    prior = await repo.list_by_employee(db, employee_number)
    seq_no = seq_inference.default_seq_no(
        prior, start_date=start_date, end_date=None, hire_date=employee.hire_date,
    )
    term_type, years = term_for_seq(seq_no)
    end_date = compute_end_date(start_date, term_type, years)
    hire_date = employee.hire_date
    years_employed = None
    if hire_date is not None and hire_date.year >= 1950 and start_date >= hire_date:
        years_employed = round((start_date - hire_date).days / 365.25, 1)
    return {
        "employee_number": employee_number,
        "seq_no": seq_no,
        "seq_label": next_term_preview(seq_no),
        "term_type": term_type,
        "term_years": years,
        "end_date": end_date.isoformat() if end_date else None,
        "years_employed": years_employed,
        "existing_contracts": len(prior),
    }


async def _ensure_seq_free(db: AsyncSession, employee_number: str, seq_no: int) -> None:
    if await repo.get_by_employee_seq(db, employee_number, seq_no):
        raise DuplicateException("合同", f"工号 {employee_number} 第 {seq_no} 次")


# ─── 录入 / 编辑 / 删除 ───


async def create_contract(
    db: AsyncSession,
    *,
    employee_number: str,
    start_date: date,
    end_date: date | None,
    sign_date: date | None = None,
    remark: str | None = None,
    seq_no: int | None = None,
    user_id: UUID | None = None,
    origin: str = LaborContract.ORIGIN_MANUAL,
) -> LaborContract:
    """录一份合同。seq_no 缺省放进这位员工的合同时间线里推；期限按实际起止日期归纳。

    end_date 为空即无固定期限。已离职人员的合同不在这里录（归离职合同台账）。
    """
    employee = await repo.get_employee(db, employee_number)
    if not employee:
        raise NotFoundException("员工档案", f"工号 {employee_number}")
    if await repo.is_departed(db, employee_number):
        raise AppException(message="该员工已离职，合同请在离职合同台账归档")
    validate_period(start_date, end_date)
    if seq_no is None:
        seq_no = seq_inference.default_seq_no(
            await repo.list_by_employee(db, employee_number),
            start_date=start_date, end_date=end_date, hire_date=employee.hire_date,
        )
    elif seq_no < 1:
        raise AppException(message="签订次数必须是从 1 开始的整数")
    await _ensure_seq_free(db, employee_number, seq_no)

    term_type, years = term_from_dates(start_date, end_date)
    contract = LaborContract(
        employee_number=employee.employee_number,
        name=employee.name,
        department=employee.department,
        position=employee.position,
        seq_no=seq_no,
        term_type=term_type,
        term_years=years,
        start_date=start_date,
        end_date=end_date,
        sign_date=sign_date,
        origin=origin,
        remark=remark,
        created_by=user_id,
    )
    db.add(contract)
    await db.flush()
    logger.info("录入劳动合同: %s 第%d次 %s~%s",
                employee_number, seq_no, start_date, contract.end_date)
    # 续签后录入的新合同：把这位员工还在走的续签记录收尾
    await renewal.complete_if_extended(db, contract)
    return contract


async def update_contract(
    db: AsyncSession, contract: LaborContract,
    *, seq_no: int, start_date: date, end_date: date | None,
    sign_date: date | None, position: str | None, remark: str | None,
    user_id: UUID | None = None,
) -> LaborContract:
    """编辑合同（整份覆盖：次数、起止、签订日、岗位快照、备注都以本次提交为准）。

    改了次数或起止日期后，已归档扫描件的展示名（工号_姓名_第N次_起止）跟着改。
    """
    validate_period(start_date, end_date)
    if seq_no < 1:
        raise AppException(message="签订次数必须是从 1 开始的整数")
    if seq_no != contract.seq_no:
        await _ensure_seq_free(db, contract.employee_number, seq_no)
    renamed = (
        seq_no != contract.seq_no
        or start_date != contract.start_date
        or end_date != contract.end_date
    )
    term_type, years = term_from_dates(start_date, end_date)
    contract.seq_no = seq_no
    contract.start_date = start_date
    contract.end_date = end_date
    contract.term_type = term_type
    contract.term_years = years
    contract.sign_date = sign_date
    contract.position = position
    contract.remark = remark
    contract.updated_by = user_id
    await db.flush()
    if renamed:
        await archive_service.rename_versions(db, contract)
    # 有人把到期日直接改晚而没另录一份：续签同样算办完
    await renewal.complete_if_extended(db, contract)
    return await get_or_404(db, contract.id)


async def delete_contract(
    db: AsyncSession, contract: LaborContract, *, user_id: UUID | None = None,
) -> None:
    """删掉一份录错的合同：合同行软删；它的扫描件版本一并软删（存储文件保留，可找回）。"""
    contract.is_deleted = True
    contract.updated_by = user_id
    for version in await repo.list_versions(db, contract.id):
        version.is_deleted = True
        version.is_current = False
        version.updated_by = user_id
    await db.flush()
    logger.info("删除劳动合同: %s 第%d次", contract.employee_number, contract.seq_no)
